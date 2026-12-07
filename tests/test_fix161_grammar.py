r"""Fix 161 (CVE-2026-126431 OpenEMR corpus): the four grammar/lexer gaps left
after Fix 160 on the real v8_2_0 sparse tree.

A full-tree re-scan on 2.2.15 (TaskID 9872, 1384 php) still reported
1396/1403 parsed.  The seven remaining files were replayed one by one with a
token-level spy (last shifted token) instead of a prefix bisect, and they
cluster into four distinct shapes, each pinned to the real source line:

  a) interface/reports/cdr_log.php:19
         use OpenEMR\ClinicalDecisionRules\Interface\ControllerRouter;
     — the reserved keyword INTERFACE as a namespace segment (legal since the
       PHP 7.0 context-sensitive lexer); `namespace_name` only admitted the
       soft-reserved list ENUM/TRAIT/MATCH/... and died on the token.
  b) portal/patient/templates/Onsite*ListView.tpl.php:75 / :115 / :672
         <% items.each(function(item) { %>
     — an Underscore.js template.  `<%` was lexed as a PHP open tag (ASP tags,
       removed in PHP 7.0), so the template's JavaScript went through the PHP
       grammar and the file died on `function(item)`; where it happened to
       parse, the AST described JavaScript as PHP.
  c) src/Services/FHIR/FhirMedicationService.php:122-123
             [... '12' => ['puff', 'C42944']
             ][$dataRecord['form']] ?? ['', ''];
     — a subscript directly on a short-array literal (PHP 5.5+ dereferencable
       syntax); only the `array(...)[...]` spelling had a production (Fix 108).
  d) src/Services/FHIR/Observation/FhirObservation*PreferenceService.php:41-42
         private const LOINC_SYSTEM = FhirCodeSystemConstants::LOINC ?? 'http://loinc.org';
     — `??` in a constant expression; `static_scalar` only knew `.`.
"""
import os
import pytest
from phply import phplex, phpast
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
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)


def _first(tree, cls, **where):
    for node in _walk(tree):
        if isinstance(node, cls) and all(getattr(node, k, None) == v for k, v in where.items()):
            return node
    raise AssertionError(f"no {cls.__name__}{where} in tree")


# --- a) reserved keyword as a namespace segment ---------------------------------

def test_reserved_keyword_namespace_segment_in_use():
    tree = _parse("<?php\nuse OpenEMR\\ClinicalDecisionRules\\Interface\\ControllerRouter;\n"
                  "use OpenEMR\\Common\\Acl\\AccessDeniedException;\n")
    names = [n.name for n in _walk(tree) if isinstance(n, phpast.UseDeclaration)]
    assert names == ['OpenEMR\\ClinicalDecisionRules\\Interface\\ControllerRouter',
                     'OpenEMR\\Common\\Acl\\AccessDeniedException']


def test_reserved_keyword_namespace_segment_in_fqn():
    tree = _parse("<?php\n$r = new OpenEMR\\ClinicalDecisionRules\\Interface\\ControllerRouter();\n"
                  "$r::route();\n")
    assert "OpenEMR\\ClinicalDecisionRules\\Interface\\ControllerRouter" in repr(tree).replace('\\\\', '\\')


def test_interface_declaration_still_a_declaration():
    # regression guard: INTERFACE stays the declaration keyword where it is one
    tree = _parse("<?php\ninterface Foo extends Bar {}\nclass X implements Foo {}\n")
    assert any(isinstance(n, phpast.Interface) and n.name == 'Foo' for n in tree)


# --- b) `<%` is not a PHP open tag ---------------------------------------------

def test_underscore_template_is_inline_html():
    code = ("<?php\n$this->display('_Header.tpl.php');\n?>\n"
            "<tbody>\n<% items.each(function(item) { %>\n"
            "<tr id=\"<%= _.escape(item.get('id')) %>\">\n<% }); %>\n")
    tree = _parse(code)
    html = [n for n in _walk(tree) if isinstance(n, phpast.InlineHTML)]
    assert any('<% items.each(function(item) { %>' in n.data for n in html)
    assert any('<%= _.escape(item.get(\'id\')) %>' in n.data for n in html)
    # nothing from the template became PHP: no FunctionCall named like JS
    assert not any(isinstance(n, phpast.FunctionCall) and n.name == 'each' for n in _walk(tree))


def _tokens(code):
    lx = phplex.full_lexer.clone()
    lx.input(code)
    out = []
    while True:
        t = lx.token()
        if not t:
            break
        out.append((t.type, t.value))
    return out


def test_asp_tags_do_not_open_php():
    types = _tokens("<?php echo 1; ?>\n<% echo 2; %>\n<%= 3 %>\n")
    assert ('OPEN_TAG_WITH_ECHO', '<?=') not in types
    assert ('OPEN_TAG_WITH_ECHO', '<%=') not in types
    assert ('OPEN_TAG', '<%') not in types
    assert ('CLOSE_TAG', '%>') not in types
    assert [v.rstrip('\n') for ty, v in types if ty == 'CLOSE_TAG'] == ['?>']
    assert sum(1 for ty, v in types if ty == 'INLINE_HTML' and '<% echo 2; %>' in v) == 1


def test_short_and_echo_tags_untouched():
    tags = [t for t in _tokens("x<?= $a ?>y<?= $b ?><? echo $c; ?>z<?php echo $d; ?>")
            if t[0] in ('OPEN_TAG', 'OPEN_TAG_WITH_ECHO', 'CLOSE_TAG')]
    assert tags == [
        ('OPEN_TAG_WITH_ECHO', '<?='),
        ('CLOSE_TAG', '?>'),
        ('OPEN_TAG_WITH_ECHO', '<?='),
        ('CLOSE_TAG', '?>'),
        ('OPEN_TAG', '<?'),
        ('CLOSE_TAG', '?>'),
        ('OPEN_TAG', '<?php '),
        ('CLOSE_TAG', '?>'),
    ]


# --- c) subscript on a short-array literal ---------------------------------------

def test_array_literal_subscript():
    tree = _parse("<?php\n$x = ['a' => 1]['a'];\n")
    off = _first(tree, phpast.ArrayOffset)
    assert isinstance(off.node, phpast.Array)


def test_array_literal_subscript_gt_shape():
    code = ("<?php\n$map = [\n            '12' => ['puff', 'C42944']\n"
            "        ][$dataRecord['form']] ?? ['', ''];\n")
    tree = _parse(code)
    off = _first(tree, phpast.ArrayOffset)
    assert isinstance(off.node, phpast.Array)
    assert isinstance(off.expr, phpast.ArrayOffset)      # $dataRecord['form']
    coalesce = _first(tree, phpast.BinaryOp, op='??')
    assert isinstance(coalesce.left, phpast.ArrayOffset)


def test_array_literal_subscript_in_expr_positions():
    for code in ["$y = [1, 2][0] + 1;", "f(['k' => 'v']['k']);", "return [1, 2][1];",
                 "echo [1][0];"]:
        tree = _parse("<?php\n" + code + "\n")
        assert tree


def test_list_destructuring_untouched():
    # regression guard (the reason the rule lives at expr level, see Fix 160):
    tree = _parse("<?php\n[$a, $b] = [1, 2];\nforeach ($rows as [$x, $y]) {}\n"
                  "['k' => $c] = $arr;\n")
    assert any(isinstance(n, phpast.ListAssignment) for n in _walk(tree))


@pytest.mark.xfail(strict=True, reason="double subscript on a short-array literal "
                   "(`[1][0][0]`) is not admitted — not in any corpus so far")
def test_double_subscript_on_array_literal():
    _parse("<?php\n$x = [1, 2][0][1];\n")


