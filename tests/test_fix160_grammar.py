"""Fix 160 (CVE-2026-126431 OpenEMR): `(new Foo())->bar($a, $b)['key']`.

Array dereference on the result of a `->` member/method access whose base is
an expr-level chain — a parenthesised `new` or PHP 8.4's bare `new Foo()`.
`$obj->m()[k]` already rode the variable-level chain rules; the `new`-based
chain is built by p_expr_objectop at expr level where the trailing `[` had no
production, so EncounterccdadispatchTable.php:2063

    $row['code_text'] = (new CodeTypesService())->resolveCode($row['code'], $row['code_type'])['code_text'] ?? null;

raised SyntaxError and the whole file never entered the scan graph.
"""
import pytest
from phply import phpast
from phply.phpparse import make_parser
from phply.phplex import lexer


def _parse(code):
    parser = make_parser()
    return parser.parse(code, debug=False, lexer=lexer.clone(), tracking=True)


def _walk(node):
    if isinstance(node, phpast.Node):
        yield node
        for field in node.fields:
            yield from _walk(getattr(node, field, None))


CODES = [
    "$y = (new Foo())->bar()['x'];",
    "$y = new Foo()->bar()['x'];",                    # PHP 8.4: new without parens
    "$y = (new $cls())->bar()['x'];",                 # dynamic class name
    "$y = (new Foo())->bar()->baz()['x'];",           # subscript on the last link
    "$row['c'] = (new CodeTypesService())->resolveCode($row['code'], $row['code_type'])['code_text'] ?? null;",
    "return (new Foo())->bar()['x'];",
    "$y = (new Foo())->bar()['x']->baz();",
    "echo (new Foo())->bar()['x'];",
    "$z[(new Foo())->bar()['x']] = 1;",
    "$y = (new Foo())->bar['x'];",                    # property dims (pre-existing, regression guard)
    "$y = (new Foo())->bar();",
    "$y = (new Foo())['x'];",
    "$y = $this->bar()['x'];",                        # variable-level chain (pre-existing, regression guard)
    "$y = Foo::bar()['x'];",
]


@pytest.mark.parametrize("code", CODES)
def test_parses(code):
    tree = _parse("<?php\n" + code + "\n")
    assert tree


def _first(tree, cls):
    for node in _walk(tree[0]):
        if isinstance(node, cls):
            return node
    raise AssertionError(f"no {cls.__name__} in tree")


def test_gt_line_shape_array_offset_wraps_method_call():
    tree = _parse("<?php\n$row['c'] = (new CodeTypesService())->resolveCode($row['code'], $row['code_type'])['code_text'] ?? null;\n")
    offset = _first(tree, phpast.ArrayOffset)
    # the outermost ArrayOffset is the dereference on the call result (the
    # `$row['c']` / `$row['code']` offsets are nested deeper or to the left)
    offsets = [n for n in _walk(tree[0]) if isinstance(n, phpast.ArrayOffset)]
    call_offsets = [o for o in offsets if isinstance(o.node, phpast.MethodCall)]
    assert len(call_offsets) == 1
    ao = call_offsets[0]
    assert ao.expr == 'code_text'
    assert isinstance(ao.node, phpast.MethodCall)
    assert ao.node.name == 'resolveCode'
    assert isinstance(ao.node.node, phpast.Assignment)   # pre-existing phply shape: `$x = (new S())->m()` keeps the assignment as the call base
    assert isinstance(ao.node.node.expr, phpast.New)
    assert ao.node.node.expr.name == 'CodeTypesService'
    assert ao.lineno == 2


@pytest.mark.xfail(strict=True, reason="Fix 160 is an expr-level production: a SECOND direct subscript on the "
                   "dereferenced call result is not admitted (no `expr LBRACKET` rule).  The first, variable-level "
                   "formulation admitted it but broke `foreach ($a as [$x, $y])` and 24 frozen-corpus files "
                   "(LALR merge), so the narrower rule shipped; not present in any corpus so far.")
def test_double_subscript_not_admitted():
    _parse("<?php\n$y = (new Foo())->bar()['x']['y'];\n")


def test_lineno_of_subscript_is_bracket_line():
    tree = _parse("<?php\n$y = (new Foo())\n    ->bar()\n    ['x'];\n")
    offsets = [n for n in _walk(tree[0]) if isinstance(n, phpast.ArrayOffset)]
    assert offsets[0].lineno == 4


def test_post_subscript_chain_rides_expr_objectop():
    # after the subscript the result is an expr, so `->baz()` is built by
    # p_expr_objectop with the ArrayOffset as its base (same as `$this->bar()['x']->baz()`)
    tree = _parse("<?php\n$y = (new Foo())->bar()['x']->baz();\n")
    outer = tree[0]
    while not isinstance(outer, phpast.MethodCall) and getattr(outer, 'node', None) is not None:
        outer = outer.node
    assert isinstance(outer, phpast.MethodCall) and outer.name == 'baz'
    assert isinstance(outer.node, phpast.ArrayOffset) and outer.node.expr == 'x'
    assert isinstance(outer.node.node, phpast.MethodCall) and outer.node.node.name == 'bar'


NEGATIVE = [
    "$y = (new Foo())['x' ;",
    "$y = (new Foo())->bar()['x'] ; }",
    "$y = (new Foo())->bar()['x'",
]


@pytest.mark.parametrize("code", NEGATIVE)
def test_still_rejected(code):
    with pytest.raises(SyntaxError):
        _parse("<?php\n" + code + "\n")


def test_real_corpus_file_parses(tmp_path):
    # the 3700-line file from the advisory (optional: skipped when the OpenEMR
    # sparse tree is not on this machine)
    import os
    path = ("/tmp/cve-2026-124450/oe-sparse/interface/modules/zend_modules/module/"
            "Carecoordination/src/Carecoordination/Model/EncounterccdadispatchTable.php")
    if not os.path.isfile(path):
        pytest.skip("OpenEMR sparse tree not present")
    with open(path, encoding='utf-8', errors='replace') as f:
        tree = _parse(f.read())
    assert any(isinstance(n, phpast.Class) for n in tree)
