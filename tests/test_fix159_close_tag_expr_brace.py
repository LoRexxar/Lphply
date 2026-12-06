"""Fix 159 (CVE-2025-55343 Quipux): `?>` directly after an EXPRESSION brace.

The FilteredLexer rewrites a close tag into `;` only where the grammar
needs a statement terminator.  It deliberately drops the tag after `{`,
`:` and `}` (statement blocks have no empty-statement production).  But a
`}` can also close an EXPRESSION — `${'a'.$b}`, `$row->{$col}`, a closure
or match body — and PHP's close tag terminates that expression just like
any other.  Before the fix the tag was dropped and the inline HTML that
followed became a syntax error (Quipux adm_archivo_nivel.php:139 /
adm_trd_nivel.php:139:

    <input ... value="<?=${'nom_'.$i}?>" onfocus="ver_datos(<?=$i+1?>)">

→ `SyntaxError('invalid syntax', ... '" onfocus="ver_datos(')`).
"""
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
    elif isinstance(node, (list, tuple)):
        for child in node:
            yield from _walk(child)


def _echoes(tree):
    return [n for n in _walk(tree) if isinstance(n, phpast.Echo)]


def _html(tree):
    return ''.join(n.data for n in _walk(tree) if isinstance(n, phpast.InlineHTML))


def test_short_echo_variable_variable_then_attr():
    tree = _parse('<?= ${\'nom_\'.$i} ?>')
    assert tree and isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.Variable)


def test_short_echo_variable_variable_nospace_then_attr():
    code = '<input value="<?=${\'nom_\'.$i}?>" onfocus="ver_datos(<?=$i+1?>)">'
    tree = _parse(code)
    echoes = _echoes(tree)
    assert len(echoes) == 2
    assert isinstance(echoes[0].nodes[0], phpast.Variable)
    assert isinstance(echoes[1].nodes[0], phpast.BinaryOp)
    # inline html before / between / after the two echo statements
    assert _html(tree) == '<input value="" onfocus="ver_datos()">'


def test_short_echo_dynamic_property():
    tree = _parse('<?= $row->{$col} ?>')
    assert isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.ObjectProperty)


def test_short_echo_nullsafe_dynamic_property():
    tree = _parse('<?= $row?->{$col} ?>')
    assert isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.NullsafeProperty)


def test_long_echo_variable_variable_without_semicolon():
    tree = _parse("<?php echo ${'a'} ?>")
    assert isinstance(tree[0], phpast.Echo)


def test_short_echo_closure_body():
    tree = _parse('<?= function () { return 1; } ?>')
    assert isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.Closure)


def test_short_echo_closure_with_use_and_string_interpolation():
    tree = _parse('<?= function () use ($a) { $s = "{$a}"; return $s; } ?>')
    assert isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.Closure)


def test_short_echo_match_body():
    tree = _parse('<?= match ($x) { 1 => 2, default => 3 } ?>')
    assert isinstance(tree[0], phpast.Echo)
    assert isinstance(tree[0].nodes[0], phpast.Match)


def test_statement_blocks_keep_dropping_the_tag():
    # No `;` may be inserted after a statement block: the grammar has no
    # empty statement, so these must keep parsing exactly as before.
    _parse('<?php if (1) { } ?>html')
    _parse('<?php if (1): ?>html<?php else: ?>html2<?php endif ?>')
    _parse('<?php function f() { } ?>html')
    _parse('<?php class X { public $a = 1; } ?>html')
    _parse('<?php try { } catch (Exception $e) { } ?>html')
    _parse('<?php foreach ($a as $b) { } ?>html')
    _parse('<?php switch ($x) { case 1: break; } ?>html')
    _parse('<?php if (1) { } elseif (2) { } else { } ?>html')
    # named function declaration followed by the tag — statement level
    _parse('<?php function f($a = 1 + 2) { return $a; } ?>html')


def test_plain_short_echo_unchanged():
    tree = _parse('<?= $i+1 ?>')
    assert isinstance(tree[0], phpast.Echo)
    tree = _parse('<?= \'a\'.$i ?>')
    assert isinstance(tree[0], phpast.Echo)


def test_quipux_adm_nivel_shape_parses():
    code = (
        '<?php for ($i = 0; $i < 3; $i++) { ?>\n'
        '    <tr><td><input type="text" value="<?=${\'nom_\'.$i}?>" onfocus="ver_datos(<?=$i+1?>)">\n'
        '    <input type="text" value="<?=${\'desc_\'.$i}?>"></td></tr>\n'
        '<? } ?>'
    )
    tree = _parse(code)
    assert tree is not None
    assert len(_echoes(tree)) == 3
