# -----------------------------------------------------------------------------
# phpparse.py
#
# A parser for PHP.
# -----------------------------------------------------------------------------

import os
import sys
from . import phplex
from . import phpast as ast
import ply.yacc as yacc

if sys.version_info[0] == 3:
    string_type = str
else:
    string_type = basestring

# Get the token map
tokens = phplex.tokens


def _linespan(p, n):
    """Get (start_line, end_line) for symbol n in production p."""
    try:
        return p.linespan(n)
    except AttributeError:
        line = p.lineno(n)
        return (line, line)


def _mkpos(p, n=1):
    """Create lineno/end_lineno kwargs from production p at symbol n."""
    start, end = _linespan(p, n)
    return {'lineno': start, 'end_lineno': end}

precedence = (
    ('left', 'INCLUDE', 'INCLUDE_ONCE', 'EVAL', 'REQUIRE', 'REQUIRE_ONCE'),
    ('left', 'COMMA'),
    ('left', 'LOGICAL_OR'),
    ('left', 'LOGICAL_XOR'),
    ('left', 'LOGICAL_AND'),
    ('right', 'PRINT'),
    ('left', 'EQUALS', 'PLUS_EQUAL', 'MINUS_EQUAL', 'MUL_EQUAL', 'DIV_EQUAL', 'CONCAT_EQUAL', 'MOD_EQUAL', 'AND_EQUAL', 'OR_EQUAL', 'XOR_EQUAL', 'SL_EQUAL', 'SR_EQUAL', 'COALESCE_EQUAL', 'POW_EQUAL'),
    ('left', 'QUESTION'),
    ('left', 'BOOLEAN_OR'),
    ('right', 'COALESCE'),
    ('left', 'BOOLEAN_AND'),
    ('left', 'OR'),
    ('left', 'XOR'),
    ('left', 'AND'),
    ('nonassoc', 'IS_EQUAL', 'IS_NOT_EQUAL', 'IS_IDENTICAL', 'IS_NOT_IDENTICAL'),
    ('nonassoc', 'IS_SMALLER', 'IS_SMALLER_OR_EQUAL', 'IS_GREATER', 'IS_GREATER_OR_EQUAL', 'SPACESHIP'),
    # PHP 8.5: Pipe operator precedence (between comparison and concat, like PHP's zend_parser)
    ('left', 'PIPE'),
    ('left', 'SL', 'SR'),
    ('left', 'PLUS', 'MINUS', 'CONCAT'),
    ('right', 'POW'),
    ('left', 'MUL', 'DIV', 'MOD'),
    ('right', 'BOOLEAN_NOT'),
    ('nonassoc', 'INSTANCEOF'),
    ('right', 'NOT', 'INC', 'DEC', 'INT_CAST', 'DOUBLE_CAST', 'STRING_CAST', 'ARRAY_CAST', 'OBJECT_CAST', 'BOOL_CAST', 'UNSET_CAST', 'VOID_CAST', 'AT'),
    ('right', 'LBRACKET'),
    ('nonassoc', 'NEW', 'CLONE'),
    ('left', 'THROW'),
    # ('left', 'ELSEIF'),
    # ('left', 'ELSE'),
    ('left', 'ENDIF'),
    ('right', 'STATIC', 'ABSTRACT', 'FINAL', 'PRIVATE', 'PROTECTED', 'PUBLIC'),
)

def process_php_string_escapes(s):
    # TODO: actual processing - turn php escape sequences into actual chars
    res = ''
    i = iter(s)
    for c in i:
        if c == '\\':
            c = next(i)
            if c == 'n':
                res += '\n'
            elif c == 'r':
                res += '\r'
            elif c == 't':
                res += '\t'
            elif c == '"':
                res += '"'
            elif c == "'":
                res += "'"
            elif c == 'x':
                try:
                    x = next(i)
                except StopIteration:
                    res += "\\x"
                    break
                try:
                    x += next(i)
                except StopIteration:
                    # one character \xH sequence is actually valid in php
                    pass

                try:
                    x = int(x, 16)
                    res += chr(x)
                except ValueError:
                    # TODO: find out what php does with broken literals
                    res += '\\x'+x
            elif c == '\\':
                res += '\\'
            else:
                res += c
        else:
            res += c
    return res

def p_start(p):
    'start : top_statement_list'
    p[0] = p[1]

def p_top_statement_list(p):
    '''top_statement_list : top_statement_list top_statement
                          | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_top_statement(p):
    '''top_statement : statement
                     | function_declaration_statement
                     | class_declaration_statement
                     | HALT_COMPILER LPAREN RPAREN SEMI'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        # ???
        pass

def p_top_statement_namespace(p):
    '''top_statement : NAMESPACE namespace_name SEMI
                     | NAMESPACE LBRACE top_statement_list RBRACE
                     | NAMESPACE namespace_name LBRACE top_statement_list RBRACE'''
    if len(p) == 4:
        p[0] = ast.Namespace(p[2], [], lineno=p.lineno(1))
    elif len(p) == 5:
        p[0] = ast.Namespace(None, p[3], lineno=p.lineno(1))
    else:
        p[0] = ast.Namespace(p[2], p[4], lineno=p.lineno(1))

def p_top_statement_constant(p):
    'top_statement : CONST constant_declarations SEMI'
    p[0] = ast.ConstantDeclarations(p[2], lineno=p.lineno(1))

def p_top_statement_use(p):
    '''top_statement : USE use_declarations SEMI
                     | USE FUNCTION use_declarations SEMI
                     | USE CONST use_declarations SEMI
                     | USE use_group SEMI'''
    if len(p) == 4:
        p[0] = ast.UseDeclarations(p[2], lineno=p.lineno(1))
    else:
        p[0] = ast.UseDeclarations(p[3], lineno=p.lineno(1))

def p_use_group(p):
    # Fix 107: PHP 7 grouped use statements — `use A\B\{C, D as E, F\G};`
    # (OpenEMR corpus: interface/billing/billing_tracker.php etc.).  The
    # group is flattened into fully-qualified UseDeclaration entries so the
    # downstream AST shape is identical to ungrouped `use A\B\C;`.
    '''use_group : namespace_name NS_SEPARATOR LBRACE grouped_use_declarations RBRACE
                | NS_SEPARATOR namespace_name NS_SEPARATOR LBRACE grouped_use_declarations RBRACE'''
    if len(p) == 6:
        prefix, decls = p[1], p[4]
    else:
        prefix, decls = p[1] + p[2], p[5]
    p[0] = [ast.UseDeclaration(prefix + '\\' + name, alias, lineno=ln)
            for name, alias, ln in decls]

def p_grouped_use_declarations(p):
    '''grouped_use_declarations : grouped_use_declarations COMMA grouped_use_declaration
                                | grouped_use_declaration
                                | grouped_use_declarations COMMA'''
    # Fix 107: trailing comma before `}` (PHP 7.3+, OpenEMR uses it).
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    elif len(p) == 3:
        p[0] = p[1]
    else:
        p[0] = [p[1]]

def p_grouped_use_declaration(p):
    '''grouped_use_declaration : namespace_name
                               | namespace_name AS STRING'''
    if len(p) == 2:
        p[0] = (p[1], None, p.lineno(1))
    else:
        p[0] = (p[1], p[3], p.lineno(1))

def p_use_declarations(p):
    '''use_declarations : use_declarations COMMA use_declaration
                        | use_declaration'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_use_declaration(p):
    '''use_declaration : namespace_name
                       | NS_SEPARATOR namespace_name
                       | namespace_name AS STRING
                       | NS_SEPARATOR namespace_name AS STRING'''
    if len(p) == 2:
        p[0] = ast.UseDeclaration(p[1], None, lineno=p.lineno(1))
    elif len(p) == 3:
        p[0] = ast.UseDeclaration(p[1] + p[2], None, lineno=p.lineno(1))
    elif len(p) == 4:
        p[0] = ast.UseDeclaration(p[1], p[3], lineno=p.lineno(2))
    else:
        p[0] = ast.UseDeclaration(p[1] + p[2], p[4], lineno=p.lineno(1))

def p_constant_declarations(p):
    '''constant_declarations : constant_declarations COMMA constant_declaration
                             | constant_declaration'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_constant_declaration(p):
    # Fix 108 (CVE-2026-44381): constant names may be reserved words
    # (PHP 7.0+: `const NAMESPACE = ...` in BenchmarkTool).  The value slot
    # is unchanged; only the name widens from bare STRING.
    'constant_declaration : identifier_or_reserved EQUALS static_expr'
    p[0] = ast.ConstantDeclaration(p[1], p[3], lineno=p.lineno(1))

def p_inner_statement_list(p):
    '''inner_statement_list : inner_statement_list inner_statement
                            | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_inner_statement(p):
    '''inner_statement : statement
                       | function_declaration_statement
                       | class_declaration_statement
                       | HALT_COMPILER LPAREN RPAREN SEMI'''
    assert len(p) == 2, "__HALT_COMPILER() can only be used from the outermost scope"
    p[0] = p[1]

def p_inner_statement_yield(p):
    '''inner_statement : YIELD SEMI
                       | YIELD expr SEMI
                       | YIELD expr DOUBLE_ARROW expr SEMI
                       | YIELD FROM expr SEMI'''
    if len(p) == 3:
        p[0] = ast.Yield(None, None, lineno=p.lineno(1))
    elif len(p) == 4:
        p[0] = ast.Yield(None, p[2], lineno=p.lineno(1))
    elif len(p) == 5:
        # `yield from $gen` — delegate to the inner iterable.  Modelled as
        # a Yield whose value is the iterable (key None), same as phply
        # upstream; consumers that need the distinction check for the
        # 'from' keyword via node position.
        p[0] = ast.Yield(None, p[3], lineno=p.lineno(1))
    else:
        p[0] = ast.Yield(p[2], p[4], lineno=p.lineno(1))

def p_statement_block(p):
    'statement : LBRACE inner_statement_list RBRACE'
    p[0] = ast.Block(p[2], lineno=p.lineno(1))

def p_statement_if(p):
    '''statement : IF LPAREN expr RPAREN statement elseif_list else_single
                 | IF LPAREN expr RPAREN COLON inner_statement_list new_elseif_list new_else_single ENDIF SEMI'''
    if len(p) == 8:
        p[0] = ast.If(p[3], p[5], p[6], p[7], lineno=p.lineno(1))
    else:
        p[0] = ast.If(p[3], ast.Block(p[6], lineno=p.lineno(5)),
                      p[7], p[8], lineno=p.lineno(1))

def p_statement_while(p):
    'statement : WHILE LPAREN expr RPAREN while_statement'
    p[0] = ast.While(p[3], p[5], lineno=p.lineno(1))

def p_statement_do_while(p):
    'statement : DO statement WHILE LPAREN expr RPAREN SEMI'
    p[0] = ast.DoWhile(p[2], p[5], lineno=p.lineno(1))

def p_statement_for(p):
    'statement : FOR LPAREN for_expr SEMI for_expr SEMI for_expr RPAREN for_statement'
    p[0] = ast.For(p[3], p[5], p[7], p[9], lineno=p.lineno(1))

def p_statement_foreach(p):
    'statement : FOREACH LPAREN expr AS foreach_variable foreach_optional_arg RPAREN foreach_statement'
    if p[6] is None:
        p[0] = ast.Foreach(p[3], None, p[5], p[8], lineno=p.lineno(1))
    else:
        p[0] = ast.Foreach(p[3], p[5].name, p[6], p[8], lineno=p.lineno(1))

def p_statement_switch(p):
    'statement : SWITCH LPAREN expr RPAREN switch_case_list'
    p[0] = ast.Switch(p[3], p[5], lineno=p.lineno(1))

def p_statement_break(p):
    '''statement : BREAK SEMI
                 | BREAK expr SEMI'''
    if len(p) == 3:
        p[0] = ast.Break(None, lineno=p.lineno(1))
    else:
        p[0] = ast.Break(p[2], lineno=p.lineno(1))

def p_statement_continue(p):
    '''statement : CONTINUE SEMI
                 | CONTINUE expr SEMI'''
    if len(p) == 3:
        p[0] = ast.Continue(None, lineno=p.lineno(1))
    else:
        p[0] = ast.Continue(p[2], lineno=p.lineno(1))

def p_statement_return(p):
    '''statement : RETURN SEMI
                 | RETURN expr SEMI'''
    if len(p) == 3:
        p[0] = ast.Return(None, lineno=p.lineno(1))
    else:
        p[0] = ast.Return(p[2], lineno=p.lineno(1))

def p_statement_global(p):
    'statement : GLOBAL global_var_list SEMI'
    p[0] = ast.Global(p[2], lineno=p.lineno(1))

def p_statement_static(p):
    'statement : STATIC static_var_list SEMI'
    p[0] = ast.Static(p[2], lineno=p.lineno(1))

def p_statement_echo(p):
    'statement : ECHO echo_expr_list SEMI'
    p[0] = ast.Echo(p[2], lineno=p.lineno(1))

def p_statement_inline_html(p):
    'statement : INLINE_HTML'
    p[0] = ast.InlineHTML(p[1], lineno=p.lineno(1))

def p_statement_expr(p):
    'statement : expr SEMI'
    p[0] = p[1]

def p_statement_unset(p):
    'statement : UNSET LPAREN unset_variables RPAREN SEMI'
    p[0] = ast.Unset(p[3], lineno=p.lineno(1))

def p_statement_empty(p):
    'statement : SEMI'
    pass

def p_statement_try(p):
    'statement : TRY LBRACE inner_statement_list RBRACE additional_catches maybe_finally'
    p[0] = ast.Try(p[3], p[5], p[6], lineno=p.lineno(1))

def p_additional_catches(p):
    '''additional_catches : additional_catches CATCH LPAREN catch_type_list VARIABLE RPAREN LBRACE inner_statement_list RBRACE
                          | additional_catches CATCH LPAREN catch_type_list RPAREN LBRACE inner_statement_list RBRACE
                          | empty'''
    if len(p) == 10:
        p[0] = p[1] + [ast.Catch(p[4], ast.Variable(p[5], lineno=p.lineno(5)),
                                 p[8], lineno=p.lineno(2))]
    elif len(p) == 9:
        p[0] = p[1] + [ast.Catch(p[4], None, p[7], lineno=p.lineno(2))]
    else:
        p[0] = []

def p_catch_type_list(p):
    '''catch_type_list : catch_type_list OR fully_qualified_class_name
                       | fully_qualified_class_name'''
    if len(p) == 4:
        p[0] = p[1] + ' | ' + p[3]
    else:
        p[0] = p[1]

def p_maybe_finally(p):
    '''maybe_finally : FINALLY LBRACE inner_statement_list RBRACE
                     | empty'''
    if len(p) == 5:
        p[0] = ast.Finally(p[3], lineno=p.lineno(2))
    else:
        p[0] = None

def p_statement_throw(p):
    'statement : THROW expr SEMI'
    p[0] = ast.Throw(p[2], lineno=p.lineno(1))

def p_statement_goto(p):
    'statement : GOTO STRING SEMI'
    p[0] = ast.Goto(p[2], lineno=p.lineno(1))

def p_statement_label(p):
    'inner_statement : STRING COLON'
    p[0] = ast.Label(p[1], lineno=p.lineno(1))

def p_expr_throw(p):
    'expr : THROW expr'
    p[0] = ast.Throw(p[2], lineno=p.lineno(1))

def p_expr_match(p):
    'expr : MATCH LPAREN expr RPAREN LBRACE match_list RBRACE'
    p[0] = ast.Match(p[3], p[6], lineno=p.lineno(1))

def p_match_list(p):
    '''match_list : empty
                  | non_empty_match_list possible_comma'''
    if len(p) == 2:
        p[0] = []
    else:
        p[0] = p[1]

def p_non_empty_match_list(p):
    '''non_empty_match_list : non_empty_match_list COMMA match_pair
                            | match_pair'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_match_pair(p):
    'match_pair : match_condition_list DOUBLE_ARROW expr'
    p[0] = ast.MatchArm(p[1], p[3], lineno=p.lineno(2))

def p_match_pair_default(p):
    'match_pair : DEFAULT DOUBLE_ARROW expr'
    p[0] = ast.MatchDefaultArm(p[3], lineno=p.lineno(1))

def p_match_condition_list(p):
    '''match_condition_list : match_condition_list COMMA expr
                            | expr'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_statement_declare(p):
    'statement : DECLARE LPAREN declare_list RPAREN declare_statement'
    p[0] = ast.Declare(p[3], p[5], lineno=p.lineno(1))

def p_declare_list(p):
    '''declare_list : STRING EQUALS static_scalar
                    | declare_list COMMA STRING EQUALS static_scalar'''
    if len(p) == 4:
        p[0] = [ast.Directive(p[1], p[3], lineno=p.lineno(1))]
    else:
        p[0] = p[1] + [ast.Directive(p[3], p[5], lineno=p.lineno(2))]

def p_declare_statement(p):
    '''declare_statement : statement
                         | COLON inner_statement_list ENDDECLARE SEMI'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = ast.Block(p[2], lineno=p.lineno(1))

def p_elseif_list(p):
    '''elseif_list : empty
                   | elseif_list ELSEIF LPAREN expr RPAREN statement'''
    if len(p) == 2:
        p[0] = []
    else:
        p[0] = p[1] + [ast.ElseIf(p[4], p[6], lineno=p.lineno(2))]

def p_else_single(p):
    '''else_single : empty
                   | ELSE statement'''
    if len(p) == 3:
        p[0] = ast.Else(p[2], lineno=p.lineno(1))

def p_new_elseif_list(p):
    '''new_elseif_list : empty
                       | new_elseif_list ELSEIF LPAREN expr RPAREN COLON inner_statement_list'''
    if len(p) == 2:
        p[0] = []
    else:
        p[0] = p[1] + [ast.ElseIf(p[4], ast.Block(p[7], lineo=p.lineno(6)),
                                  lineno=p.lineno(2))]

def p_new_else_single(p):
    '''new_else_single : empty
                       | ELSE COLON inner_statement_list'''
    if len(p) == 4:
        p[0] = ast.Else(ast.Block(p[3], lineno=p.lineno(2)),
                        lineno=p.lineno(1))

def p_while_statement(p):
    '''while_statement : statement
                       | COLON inner_statement_list ENDWHILE SEMI'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = ast.Block(p[2], lineno=p.lineno(1))

def p_for_expr(p):
    '''for_expr : empty
                | non_empty_for_expr'''
    p[0] = p[1]

def p_non_empty_for_expr(p):
    '''non_empty_for_expr : non_empty_for_expr COMMA expr
                          | expr'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_for_statement(p):
    '''for_statement : statement
                     | COLON inner_statement_list ENDFOR SEMI'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = ast.Block(p[2], lineno=p.lineno(1))

def p_foreach_variable(p):
    '''foreach_variable : LIST LPAREN assignment_list RPAREN
                        | LBRACKET assignment_list RBRACKET
                        | variable
                        | AND variable'''
    # actually the only the value supports lists, but that's a runtime error in
    # php, so let it parse here as well
    # Fix 54: short list destruct `foreach ($a as [$p, $e])` — PHP 7.1+.
    if len(p) == 5:
        p[0] = ast.ForeachVariable(p[3], False, lineno=p.lineno(1))
    elif len(p) == 4:
        p[0] = ast.ForeachVariable(p[2], False, lineno=p.lineno(1))
    elif len(p) == 2:
        p[0] = ast.ForeachVariable(p[1], False, lineno=p.lineno(1))
    else:
        p[0] = ast.ForeachVariable(p[2], True, lineno=p.lineno(1))

def p_foreach_optional_arg(p):
    '''foreach_optional_arg : empty
                            | DOUBLE_ARROW foreach_variable'''
    if len(p) == 3:
        p[0] = p[2]

def p_foreach_statement(p):
    '''foreach_statement : statement
                         | COLON inner_statement_list ENDFOREACH SEMI'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = ast.Block(p[2], lineno=p.lineno(1))

def p_switch_case_list(p):
    '''switch_case_list : LBRACE case_list RBRACE
                        | LBRACE SEMI case_list RBRACE'''
    if len(p) == 4:
        p[0] = p[2]
    else:
        p[0] = p[3]

def p_switch_case_list_colon(p):
    '''switch_case_list : COLON case_list ENDSWITCH SEMI
                        | COLON SEMI case_list ENDSWITCH SEMI'''
    if len(p) == 5:
        p[0] = p[2]
    else:
        p[0] = p[3]

def p_case_list(p):
    '''case_list : empty
                 | case_list CASE expr case_separator inner_statement_list
                 | case_list DEFAULT case_separator inner_statement_list'''
    if len(p) == 6:
        p[0] = p[1] + [ast.Case(p[3], p[5], lineno=p.lineno(2))]
    elif len(p) == 5:
        p[0] = p[1] + [ast.Default(p[4], lineno=p.lineno(2))]
    else:
        p[0] = []

def p_case_separator(p):
    '''case_separator : COLON
                      | SEMI'''
    pass

def p_global_var_list(p):
    '''global_var_list : global_var_list COMMA global_var
                       | global_var'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_global_var(p):
    '''global_var : VARIABLE
                  | DOLLAR variable
                  | DOLLAR LBRACE expr RBRACE'''
    if len(p) == 2:
        p[0] = ast.Variable(p[1], lineno=p.lineno(1))
    elif len(p) == 3:
        p[0] = ast.Variable(p[2], lineno=p.lineno(1))
    else:
        p[0] = ast.Variable(p[3], lineno=p.lineno(1))

def p_static_var_list(p):
    '''static_var_list : static_var_list COMMA static_var
                       | static_var'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_static_var(p):
    # Fix 121 (CVE-2026-111215 pfSense corpus): PHP static-local-var
    # initializers are arbitrary runtime expressions evaluated lazily at
    # first execution (gwlb.inc `static $gateways = get_gateways(...)`,
    # syslog.inc, filter.inc).  The old static_scalar-only arm rejected
    # function-call initializers and killed the whole enclosing file.
    '''static_var : VARIABLE EQUALS expr
                  | VARIABLE'''
    if len(p) == 4:
        p[0] = ast.StaticVariable(p[1], p[3], lineno=p.lineno(1))
    else:
        p[0] = ast.StaticVariable(p[1], None, lineno=p.lineno(1))

def p_echo_expr_list(p):
    '''echo_expr_list : echo_expr_list COMMA expr
                      | expr'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_unset_variables(p):
    '''unset_variables : unset_variables COMMA unset_variable
                       | unset_variable'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_unset_variables_trailing_comma(p):
    # Fix 56 (corpus gate, smf): `unset($a, $b,)` — trailing comma in
    # unset() lists (PHP 7.3+, same relaxation as call arguments).
    'unset_variables : unset_variables COMMA'
    p[0] = p[1]

def p_unset_variable(p):
    'unset_variable : variable'
    p[0] = p[1]

def p_identifier_or_reserved(p):
    '''identifier_or_reserved : STRING
                              | LIST
                              | CLASS
                              | CONST
                              | NEW
                              | ECHO
                              | PRINT
                              | DEFAULT
                              | CLONE
                              | ARRAY
                              | UNSET
                              | ISSET
                              | EMPTY
                              | EVAL
                              | DIE
                              | EXIT
                              | MATCH
                              | ENUM
                              | FROM
                              | FN
                              | NAMESPACE
                              | READONLY
                              | NEVER
                              | MIXED'''
    # Fix 107: `die`/`exit` as method names (OpenEMR Installer.class.php
    # `protected function die(string $message): never` — CVE-2026-126482
    # corpus).  DIE/EXIT lex to dedicated tokens, so the method-name slot
    # must admit them explicitly.
    # Fix 108 (CVE-2026-44381 MISP corpus): PHP 7.0+ also allows the
    # soft-reserved words as method/constant names — the MISP corpus has
    # `public function from(...)` (CakeEmail, FROM), `function match($url)`
    # (CakeRoute/PluginShortRoute/RedirectRoute, MATCH), `enum()`
    # (Set::enum) and `const NAMESPACE = ...` (BenchmarkTool).  LALR-safe:
    # these tokens only appear in this slot after a FUNCTION/CONST anchor.
    p[0] = p[1]

def p_function_declaration_statement(p):
    'function_declaration_statement : FUNCTION is_reference identifier_or_reserved LPAREN parameter_list RPAREN optional_return_type LBRACE inner_statement_list RBRACE'
    p[0] = ast.Function(p[3], p[5], p[9], p[2], return_type=p[7], lineno=p.lineno(1))

def p_class_declaration_statement(p):
    '''class_declaration_statement : class_entry_type STRING extends_from implements_list LBRACE class_statement_list RBRACE
                                   | INTERFACE STRING interface_extends_list LBRACE class_statement_list RBRACE
                                   | TRAIT STRING LBRACE trait_statement_list RBRACE
                                   | ENUM STRING optional_enum_backing_type implements_list LBRACE enum_statement_list RBRACE'''
    if len(p) == 8:
        if p.slice[1].type == "ENUM":
            stmts = []
            for s in p[6]:
                if not isinstance(s, ast.TraitUse):
                    stmts.append(s)
            p[0] = ast.Enum(p[2], p[3], p[4], stmts, lineno=p.lineno(2))
        else:
            traits = []
            stmts = []
            for s in p[6]:
                if isinstance(s, ast.TraitUse):
                    traits.append(s)
                else:
                    stmts.append(s)
            p[0] = ast.Class(p[2], p[1], p[3], p[4], traits, stmts, lineno=p.lineno(2))
    elif len(p) == 7:
        if p[1] == 'enum':
            traits = []
            stmts = []
            for s in p[6]:
                if isinstance(s, ast.TraitUse):
                    traits.append(s)
                else:
                    stmts.append(s)
            p[0] = ast.Enum(p[2], p[3], p[4], stmts, lineno=p.lineno(1))
        else:
            p[0] = ast.Interface(p[2], p[3], p[5], lineno=p.lineno(1))
    else:
        traits = []
        stmts = []
        for s in p[4]:
            if isinstance(s, ast.TraitUse):
                traits.append(s)
            else:
                stmts.append(s)
        p[0] = ast.Trait(p[2], traits, stmts, lineno=p.lineno(1))

def p_class_entry_type(p):
    '''class_entry_type : CLASS
                        | ABSTRACT CLASS
                        | FINAL CLASS
                        | READONLY CLASS
                        | FINAL READONLY CLASS
                        | ABSTRACT READONLY CLASS'''
    if len(p) == 3:
        p[0] = p[1].lower()
    elif len(p) == 4:
        # PHP 8.2 `final readonly class` (AzuraCast controllers).
        p[0] = p[1].lower()

def p_optional_enum_backing_type(p):
    '''optional_enum_backing_type : COLON type_expr
                                  | empty'''
    if len(p) == 3:
        p[0] = p[2]
    else:
        p[0] = None

def p_enum_statement_list(p):
    '''enum_statement_list : enum_statement_list enum_statement
                           | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_enum_statement(p):
    '''enum_statement : enum_constant SEMI
                      | method_modifiers FUNCTION is_reference identifier_or_reserved LPAREN parameter_list RPAREN optional_return_type method_body
                      | USE use_declarations SEMI
                      | USE use_declarations LBRACE trait_modifiers_list RBRACE'''
    if p.slice[1].type == 'enum_constant':
        p[0] = p[1]
    elif p.slice[1].type == 'USE':
        _names = p[2]
        if isinstance(_names, list):
            _names = ', '.join(getattr(d, 'name', str(d)) for d in _names)
        if len(p) == 4:
            p[0] = ast.TraitUse(_names, [], lineno=p.lineno(1))
        else:
            p[0] = ast.TraitUse(_names, p[4], lineno=p.lineno(1))
    else:
        p[0] = ast.Method(p[4], p[1], p[6], p[9], p[3], return_type=p[8], lineno=p.lineno(2))

def p_enum_constant(p):
    '''enum_constant : CASE STRING
                     | CASE STRING EQUALS static_expr'''
    if len(p) == 3:
        p[0] = ast.EnumCase(p[2], None, lineno=p.lineno(1))
    else:
        p[0] = ast.EnumCase(p[2], p[4], lineno=p.lineno(1))

def p_extends_from(p):
    '''extends_from : empty
                    | EXTENDS fully_qualified_class_name'''
    if len(p) == 3:
        p[0] = p[2]

def p_fully_qualified_class_name(p):
    '''fully_qualified_class_name : namespace_name
                                  | NS_SEPARATOR namespace_name
                                  | NAMESPACE NS_SEPARATOR namespace_name'''
    if len(p) == 2:
        p[0] = p[1]
    elif len(p) == 3:
        p[0] = p[1] + p[2]
    else:
        p[0] = p[1] + p[2] + p[3]

def p_implements_list(p):
    '''implements_list : IMPLEMENTS interface_list
                       | empty'''
    if len(p) == 3:
        p[0] = p[2]
    else:
        p[0] = []

def p_trait_modifiers_list(p):
    '''trait_modifiers_list : trait_modifiers_list trait_modifier
                            | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_trait_member(p):
    '''trait_member : fully_qualified_class_name DOUBLE_COLON STRING
                    | STRING'''
    if len(p) == 4:
        p[0] = ast.StaticProperty(p[1], p[3], lineno=p.lineno(2))
    else:
        p[0] = p[1]

def p_trait_modifier(p):
    '''trait_modifier : trait_member AS STRING SEMI
                      | trait_member STRING insteadof_list SEMI'''
    # Fix 56: `T1::m insteadof T2;` / `T1::m insteadof T2, T3;` — conflict
    # resolution.  `insteadof` is not a lexer token (lexed as STRING), so
    # the keyword itself arrives as p[2] and the targets follow.
    if len(p) == 5 and str(p[2]).lower() == 'insteadof':
        p[0] = ast.TraitModifier(p[1], None, None)
    else:
        p[0] = ast.TraitModifier(p[1], p[3], None)

def p_insteadof_list(p):
    '''insteadof_list : insteadof_list COMMA trait_member
                      | trait_member'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_trait_modifier_with_visibility(p):
    '''trait_modifier : trait_member AS visibility_modifier STRING SEMI
                      | trait_member AS visibility_modifier SEMI'''
    if len(p) == 6:
        p[0] = ast.TraitModifier(p[1], p[4], p[3])
    else:
        p[0] = ast.TraitModifier(p[1], None, p[3])

def p_trait_statement_list(p):
    '''trait_statement_list : trait_statement_list trait_statement
                            | empty'''

    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_trait_statement(p):
    '''trait_statement : method_modifiers FUNCTION is_reference identifier_or_reserved LPAREN parameter_list RPAREN optional_return_type method_body
                       | variable_modifiers optional_property_type class_variable_declaration SEMI
                       | class_constant_declaration SEMI
                       | USE use_declarations LBRACE trait_modifiers_list RBRACE
                       | USE use_declarations SEMI
                       | variable_modifiers optional_property_type VARIABLE LBRACE property_hook_list RBRACE
                       | variable_modifiers optional_property_type VARIABLE EQUALS static_scalar LBRACE property_hook_list RBRACE'''
    # Fix 56 (corpus gate, pagekit): `use StaticTrait, EventTrait;` —
    # multi-trait comma list. use_declarations already supports the
    # comma list + AS aliases (top_statement reuses it).  A block form
    # after a comma list is not legal PHP, so trait_modifiers_list with
    # multiple traits is tolerated but only meaningful for the
    # single-trait spelling.
    if p.slice[1].type == 'USE':
        names = p[2]
        if isinstance(names, list):
            # keep TraitUse.name a string for downstream consumers:
            # join multi-trait lists; aliases are preserved per-declaration.
            names = ', '.join(getattr(d, 'name', str(d)) for d in names)
        if len(p) == 6:
            p[0] = ast.TraitUse(names, p[4], lineno=p.lineno(1))
        else:
            p[0] = ast.TraitUse(names, [], lineno=p.lineno(1))
        return
    # CVE-2026-121429 corpus) — mirror the class_statement productions.
    if len(p) == 10:
        p[0] = ast.Method(p[4], p[1], p[6], p[9], p[3], return_type=p[8], lineno=p.lineno(2))
    elif len(p) == 6:
        p[0] = ast.TraitUse(p[2], p[4], lineno=p.lineno(1))
    elif len(p) == 5:
        p[0] = ast.ClassVariables(p[1], p[3], property_type=p[2], hooks=None, lineno=p.lineno(4))
    elif len(p) == 9:
        # property with default value + hooks
        p[0] = ast.ClassVariables(p[1], [ast.ClassVariable(p[3], p[5], lineno=p.lineno(3))],
                                   property_type=p[2], hooks=p[7], lineno=p.lineno(6))
    elif len(p) == 7:
        # property with hooks
        p[0] = ast.ClassVariables(p[1], [ast.ClassVariable(p[3], None, lineno=p.lineno(3))],
                                   property_type=p[2], hooks=p[5], lineno=p.lineno(4))
    elif len(p) == 3:
        p[0] = ast.ClassConstants(p[1], lineno=p.lineno(2))
    else:
        if p[1] == 'use':
            p[0] = ast.TraitUse(p[2], [], lineno=p.lineno(1))
        else:
            p[0] = ast.ClassConstants(p[1], lineno=p.lineno(2))

def p_class_statement_list(p):
    '''class_statement_list : class_statement_list class_statement
                            | empty'''

    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_class_statement(p):
    '''class_statement : method_modifiers FUNCTION is_reference identifier_or_reserved LPAREN parameter_list RPAREN optional_return_type method_body
                       | variable_modifiers optional_property_type class_variable_declaration SEMI
                       | class_constant_declaration SEMI
                       | USE use_declarations LBRACE trait_modifiers_list RBRACE
                       | USE use_declarations SEMI
                       | variable_modifiers optional_property_type VARIABLE LBRACE property_hook_list RBRACE
                       | variable_modifiers optional_property_type VARIABLE EQUALS static_scalar LBRACE property_hook_list RBRACE'''
    if len(p) == 10:
        p[0] = ast.Method(p[4], p[1], p[6], p[9], p[3], return_type=p[8], lineno=p.lineno(2))
    elif len(p) == 6:
        # Fix 56: use_declarations is a list; keep TraitUse.name a string.
        _names = p[2]
        if isinstance(_names, list):
            _names = ', '.join(getattr(d, 'name', str(d)) for d in _names)
        p[0] = ast.TraitUse(_names, p[4], lineno=p.lineno(1))
    elif len(p) == 5:
        p[0] = ast.ClassVariables(p[1], p[3], property_type=p[2], hooks=None, lineno=p.lineno(4))
    elif len(p) == 4:
        if p[1] == 'use':
            _names = p[2]
            if isinstance(_names, list):
                _names = ', '.join(getattr(d, 'name', str(d)) for d in _names)
            p[0] = ast.TraitUse(_names, [], lineno=p.lineno(1))
        else:
            p[0] = ast.ClassConstants(p[1], lineno=p.lineno(2))
    elif len(p) == 7:
        # PHP 8.4: Property hooks
        # variable_modifiers optional_property_type VARIABLE LBRACE property_hook_list RBRACE
        p[0] = ast.ClassVariables(p[1], [ast.ClassVariable(p[3], None, lineno=p.lineno(3))],
                                   property_type=p[2], hooks=p[5], lineno=p.lineno(4))
    elif len(p) == 9:
        # PHP 8.4: Property hooks WITH default value:
        # variable_modifiers optional_property_type VARIABLE EQUALS static_scalar LBRACE property_hook_list RBRACE
        p[0] = ast.ClassVariables(p[1], [ast.ClassVariable(p[3], p[5], lineno=p.lineno(3))],
                                   property_type=p[2], hooks=p[7], lineno=p.lineno(6))
    else:
        p[0] = ast.ClassConstants(p[1], lineno=p.lineno(2))

def p_class_variable_declaration_initial(p):
    '''class_variable_declaration : class_variable_declaration COMMA VARIABLE EQUALS static_expr
                                  | VARIABLE EQUALS static_expr'''
    if len(p) == 6:
        p[0] = p[1] + [ast.ClassVariable(p[3], p[5], lineno=p.lineno(2))]
    else:
        p[0] = [ast.ClassVariable(p[1], p[3], lineno=p.lineno(1))]

def p_class_variable_declaration_no_initial(p):
    '''class_variable_declaration : class_variable_declaration COMMA VARIABLE
                                  | VARIABLE'''
    if len(p) == 4:
        p[0] = p[1] + [ast.ClassVariable(p[3], None, lineno=p.lineno(2))]
    else:
        p[0] = [ast.ClassVariable(p[1], None, lineno=p.lineno(1))]

def p_class_constant_declaration(p):
    '''class_constant_declaration : class_constant_declaration COMMA identifier_or_reserved EQUALS static_expr
                                  | CONST identifier_or_reserved EQUALS static_expr
                                  | non_empty_member_modifiers CONST identifier_or_reserved EQUALS static_expr
                                  | CONST type_expr identifier_or_reserved EQUALS static_expr
                                  | non_empty_member_modifiers CONST type_expr identifier_or_reserved EQUALS static_expr'''
    if len(p) == 6:
        if p.slice[2].type == 'COMMA':
            # class_constant_declaration COMMA STRING EQUALS static_expr
            p[0] = p[1] + [ast.ClassConstant(p[3], p[5], const_type=None, lineno=p.lineno(2))]
        elif p.slice[1].type == 'CONST':
            # CONST type_expr STRING EQUALS static_expr
            p[0] = [ast.ClassConstant(p[3], p[5], const_type=p[2], lineno=p.lineno(1))]
        else:
            # non_empty_member_modifiers CONST STRING EQUALS static_expr (no type)
            p[0] = [ast.ClassConstant(p[3], p[5], const_type=None, lineno=p.lineno(2))]
    elif len(p) == 7:
        # non_empty_member_modifiers CONST type_expr STRING EQUALS static_expr
        p[0] = [ast.ClassConstant(p[4], p[6], const_type=p[3], lineno=p.lineno(2))]
    elif len(p) == 5:
        # CONST STRING EQUALS static_expr (no type)
        p[0] = [ast.ClassConstant(p[2], p[4], const_type=None, lineno=p.lineno(1))]

def p_interface_list(p):
    '''interface_list : interface_list COMMA fully_qualified_class_name
                      | fully_qualified_class_name'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

# PHP 8.4: Property Hooks
def p_property_hook_list(p):
    '''property_hook_list : property_hook_list property_hook
                          | property_hook'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = [p[1]]

def p_property_hook(p):
    '''property_hook : STRING DOUBLE_ARROW expr SEMI
                     | STRING LBRACE inner_statement_list RBRACE
                     | STRING LPAREN parameter_list RPAREN LBRACE inner_statement_list RBRACE
                     | STRING SEMI
                     | STRING LPAREN parameter_list RPAREN DOUBLE_ARROW expr SEMI
                     | member_modifier STRING DOUBLE_ARROW expr SEMI
                     | member_modifier STRING LBRACE inner_statement_list RBRACE
                     | member_modifier STRING LPAREN parameter_list RPAREN LBRACE inner_statement_list RBRACE
                     | member_modifier STRING SEMI
                     | member_modifier STRING LPAREN parameter_list RPAREN DOUBLE_ARROW expr SEMI'''
    if len(p) == 5 and p.slice[2].type == 'DOUBLE_ARROW':
        # STRING DOUBLE_ARROW expr SEMI (short form, e.g. get => expr;)
        p[0] = ast.PropertyHook(p[1], None, p[3], None, True)
    elif len(p) == 5 and p.slice[2].type == 'LBRACE':
        # STRING LBRACE inner_statement_list RBRACE (body form)
        p[0] = ast.PropertyHook(p[1], None, p[3], None, False)
    elif len(p) == 8:
        # STRING LPAREN parameter_list RPAREN LBRACE inner_statement_list RBRACE
        p[0] = ast.PropertyHook(p[1], p[3], p[6], None, False)
    elif len(p) == 6 and p.slice[3].type == 'DOUBLE_ARROW':
        # member_modifier STRING DOUBLE_ARROW expr SEMI
        p[0] = ast.PropertyHook(p[2], None, p[4], p[1], True)
    elif len(p) == 6 and p.slice[3].type == 'LBRACE':
        # member_modifier STRING LBRACE inner_statement_list RBRACE
        p[0] = ast.PropertyHook(p[2], None, p[4], p[1], False)
    elif len(p) == 9:
        # member_modifier STRING LPAREN parameter_list RPAREN LBRACE inner_statement_list RBRACE
        p[0] = ast.PropertyHook(p[2], p[4], p[7], p[1], False)
    elif len(p) == 3 and p.slice[2].type == 'SEMI':
        # PHP 8.4 abstract hook short form: `get;` / `set;` (interface
        # PathAwareInterface in the CVE-2026-121429 corpus). No body, no
        # expression — declaration only.
        p[0] = ast.PropertyHook(p[1], None, None, None, False)
    elif len(p) == 4 and p.slice[3].type == 'SEMI':
        # member_modifier STRING SEMI  (e.g. `public get;`)
        p[0] = ast.PropertyHook(p[2], None, None, p[1], False)
    elif len(p) == 8 and p.slice[5].type == 'DOUBLE_ARROW':
        # Fix 54: typed-param short hook `set (?string $value) => expr;`
        # (StationBackendConfiguration setters — the source entity of
        # CVE-2026-121429 itself).
        p[0] = ast.PropertyHook(p[1], p[3], p[6], None, True)
    elif len(p) == 10:
        # member_modifier STRING LPAREN parameter_list RPAREN DOUBLE_ARROW expr SEMI
        p[0] = ast.PropertyHook(p[2], p[4], p[8], p[1], True)



def p_interface_extends_list(p):
    '''interface_extends_list : EXTENDS interface_list
                              | empty'''
    if len(p) == 3:
        p[0] = p[2]

def p_variable_modifiers_non_empty(p):
    'variable_modifiers : non_empty_member_modifiers'
    p[0] = p[1]

def p_variable_modifiers_var(p):
    'variable_modifiers : VAR'
    p[0] = []

def p_method_modifiers_non_empty(p):
    'method_modifiers : non_empty_member_modifiers'
    p[0] = p[1]

def p_method_modifiers_empty(p):
    'method_modifiers : empty'
    p[0] = []

def p_method_body(p):
    '''method_body : LBRACE inner_statement_list RBRACE
                   | SEMI'''
    if len(p) == 4:
        p[0] = p[2]
    else:
        p[0] = []

def p_non_empty_member_modifiers(p):
    '''non_empty_member_modifiers : non_empty_member_modifiers member_modifier
                                  | member_modifier'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = [p[1]]

def p_visibility_modifier(p):
    '''visibility_modifier : PUBLIC
                           | PROTECTED
                           | PRIVATE'''
    p[0] = p[1].lower()

def p_member_modifier(p):
    '''member_modifier : visibility_modifier
                       | STATIC
                       | ABSTRACT
                       | FINAL
                       | READONLY
                       | visibility_modifier LPAREN STRING RPAREN'''
    # Fix 54: PHP 8.4 asymmetric visibility `private(set)` / `protected(set)`
    # — the lexer emits `set` as a plain STRING.
    if len(p) == 5:
        p[0] = p[1].lower() + '(' + p[3] + ')'
    else:
        p[0] = p[1].lower() if isinstance(p[1], str) else p[1]

def p_is_reference(p):
    '''is_reference : AND
                    | empty'''
    p[0] = p[1] is not None

def p_parameter_list(p):
    '''parameter_list : parameter_list COMMA parameter
                      | parameter
                      | parameter_list COMMA'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    elif len(p) == 3:
        p[0] = p[1]
    else:
        p[0] = [p[1]]

def p_parameter_list_empty(p):
    'parameter_list : empty'
    p[0] = []

def p_type_expr(p):
    'type_expr : fully_qualified_class_name'
    p[0] = p[1]

def p_type_expr_static(p):
    'type_expr : STATIC'
    p[0] = p[1].lower()

def p_type_expr_mixed(p):
    'type_expr : MIXED'
    p[0] = p[1].lower()

def p_type_expr_never(p):
    'type_expr : NEVER'
    p[0] = p[1].lower()

def p_type_expr_nullable(p):
    'type_expr : QUESTION type_expr'
    p[0] = "?" + p[2]

def p_type_expr_union(p):
    'type_expr : type_expr OR type_expr'
    p[0] = p[1] + "|" + p[3]

def p_type_expr_intersection(p):
    'type_expr : type_expr AND type_expr'
    p[0] = p[1] + "&" + p[3]

# PHP 8.2: DNF types - parenthesized type (for intersection groups in unions)
def p_type_expr_dnf(p):
    'type_expr : LPAREN type_expr RPAREN'
    p[0] = "(" + p[2] + ")"

def p_optional_return_type(p):
    '''optional_return_type : COLON type_expr
                            | empty'''
    if len(p) == 3:
        p[0] = p[2]
    else:
        p[0] = None

def p_optional_property_type(p):
    '''optional_property_type : type_expr
                              | empty'''
    if len(p) == 2 and p[1] is not None:
        p[0] = p[1]
    else:
        p[0] = None

def _parse_parameter(parts, lineno):
    """Parse parameter from a list of tokens (excluding rule name)."""
    # parts[0] is None (rule name placeholder), actual tokens start at index 1
    n = len(parts) - 1  # number of actual tokens
    is_nullable = parts[1] == '?'
    if is_nullable:
        type_hint = "?" + parts[2]
    else:
        type_hint = parts[1] if n >= 2 and parts[1] not in ('&',) else None

    if n == 1:  # VARIABLE
        return ast.FormalParameter(parts[1], None, False, None, lineno=lineno)
    elif n == 2 and parts[1] == '&':  # AND VARIABLE
        return ast.FormalParameter(parts[2], None, True, None, lineno=lineno)
    elif n == 2 and parts[1] == '...':  # ELLIPSIS VARIABLE (variadic)
        return ast.FormalParameter(parts[2], None, False, None, lineno=lineno)
    elif n == 2 and parts[1] != '&' and parts[1] != '...':  # class_name VARIABLE
        return ast.FormalParameter(parts[2], None, False, parts[1], lineno=lineno)
    elif n == 3 and parts[1] == '?':  # QUESTION class_name VARIABLE
        return ast.FormalParameter(parts[3], None, False, type_hint, lineno=lineno)
    elif n == 3 and parts[2] == '...':  # type_expr ELLIPSIS VARIABLE (typed variadic)
        return ast.FormalParameter(parts[3], None, False, parts[1], lineno=lineno)
    elif n == 3 and parts[2] != '&' and parts[2] != '...':  # VARIABLE EQUALS static_scalar
        return ast.FormalParameter(parts[1], parts[3], False, None, lineno=lineno)
    elif n == 3 and parts[2] == '&':  # class_name AND VARIABLE
        return ast.FormalParameter(parts[3], None, True, parts[1], lineno=lineno)
    elif n == 4 and parts[1] == '&':  # AND VARIABLE EQUALS static_scalar
        return ast.FormalParameter(parts[2], parts[4], True, None, lineno=lineno)
    elif n == 4 and parts[1] != '&' and parts[1] != '?':  # class_name VARIABLE EQUALS static_scalar
        return ast.FormalParameter(parts[2], parts[4], False, parts[1], lineno=lineno)
    elif n == 4 and parts[1] == '?':  # QUESTION class_name AND VARIABLE
        return ast.FormalParameter(parts[4], None, True, type_hint, lineno=lineno)
    elif n == 5 and parts[1] == '?':  # QUESTION class_name VARIABLE EQUALS static_scalar
        return ast.FormalParameter(parts[3], parts[5], False, type_hint, lineno=lineno)
    elif n == 5 and parts[1] != '?':  # class_name AND VARIABLE EQUALS static_scalar
        return ast.FormalParameter(parts[3], parts[5], True, parts[1], lineno=lineno)
    else:  # QUESTION class_name AND VARIABLE EQUALS static_scalar (n=6)
        return ast.FormalParameter(parts[4], parts[6], True, type_hint, lineno=lineno)

def p_parameter(p):
    # Fix 121 (CVE-2026-111215 pfSense corpus): parameter defaults widened
    # static_scalar→static_expr (util.inc msort: `$sort_flags = SORT_NATURAL
    # | SORT_FLAG_CASE`).  static_expr's first arm IS static_scalar, so this
    # is a pure widening mirroring Fix 56's property-default change.
    '''parameter : VARIABLE
                 | type_expr VARIABLE
                 | AND VARIABLE
                 | type_expr AND VARIABLE
                 | VARIABLE EQUALS static_expr
                 | type_expr VARIABLE EQUALS static_expr
                 | AND VARIABLE EQUALS static_expr
                 | type_expr AND VARIABLE EQUALS static_expr
                 | QUESTION type_expr VARIABLE
                 | QUESTION type_expr AND VARIABLE
                 | QUESTION type_expr VARIABLE EQUALS static_expr
                 | QUESTION type_expr AND VARIABLE EQUALS static_expr
                 | ELLIPSIS VARIABLE
                 | type_expr ELLIPSIS VARIABLE'''
    p[0] = _parse_parameter(list(p), p.lineno(1))

def p_parameter_promoted(p):
    '''parameter : visibility_modifier VARIABLE
                 | visibility_modifier type_expr VARIABLE
                 | visibility_modifier type_expr AND VARIABLE
                 | visibility_modifier VARIABLE EQUALS static_expr
                 | visibility_modifier type_expr VARIABLE EQUALS static_expr
                 | visibility_modifier type_expr AND VARIABLE EQUALS static_expr
                 | visibility_modifier QUESTION type_expr VARIABLE
                 | visibility_modifier QUESTION type_expr AND VARIABLE
                 | visibility_modifier QUESTION type_expr VARIABLE EQUALS static_expr
                 | visibility_modifier QUESTION type_expr AND VARIABLE EQUALS static_expr
                 | visibility_modifier READONLY VARIABLE
                 | visibility_modifier READONLY type_expr VARIABLE
                 | visibility_modifier READONLY type_expr AND VARIABLE
                 | visibility_modifier READONLY VARIABLE EQUALS static_expr
                 | visibility_modifier READONLY type_expr VARIABLE EQUALS static_expr
                 | visibility_modifier READONLY type_expr AND VARIABLE EQUALS static_expr
                 | visibility_modifier READONLY QUESTION type_expr VARIABLE
                 | visibility_modifier READONLY QUESTION type_expr AND VARIABLE
                 | visibility_modifier READONLY QUESTION type_expr VARIABLE EQUALS static_expr
                 | visibility_modifier READONLY QUESTION type_expr AND VARIABLE EQUALS static_expr
                 | READONLY visibility_modifier VARIABLE
                 | READONLY visibility_modifier type_expr VARIABLE
                 | READONLY visibility_modifier type_expr AND VARIABLE
                 | READONLY visibility_modifier VARIABLE EQUALS static_expr
                 | READONLY visibility_modifier type_expr VARIABLE EQUALS static_expr
                 | READONLY visibility_modifier type_expr AND VARIABLE EQUALS static_expr
                 | READONLY visibility_modifier QUESTION type_expr VARIABLE
                 | READONLY visibility_modifier QUESTION type_expr AND VARIABLE
                 | READONLY visibility_modifier QUESTION type_expr VARIABLE EQUALS static_expr
                 | READONLY visibility_modifier QUESTION type_expr AND VARIABLE EQUALS static_expr
                 | READONLY type_expr VARIABLE
                 | READONLY type_expr AND VARIABLE
                 | READONLY VARIABLE
                 | READONLY type_expr VARIABLE EQUALS static_expr
                 | READONLY type_expr AND VARIABLE EQUALS static_expr
                 | READONLY QUESTION type_expr VARIABLE
                 | READONLY QUESTION type_expr AND VARIABLE
                 | READONLY QUESTION type_expr VARIABLE EQUALS static_expr
                 | READONLY QUESTION type_expr AND VARIABLE EQUALS static_expr
                 | visibility_modifier type_expr VARIABLE LBRACE property_hook_list RBRACE
                 | visibility_modifier type_expr VARIABLE EQUALS static_expr LBRACE property_hook_list RBRACE
                 | visibility_modifier QUESTION type_expr VARIABLE LBRACE property_hook_list RBRACE
                 | visibility_modifier QUESTION type_expr VARIABLE EQUALS static_expr LBRACE property_hook_list RBRACE'''
    # Strip visibility/readonly modifiers and parse the rest as a normal parameter.
    # readonly is promoted-property-only in PHP 8.1, so dropping it here is safe:
    # the param still records visibility via _parse_parameter(parts).
    first_tok = 1
    parts = list(p)
    # Fix 54: constructor-promotion WITH property hooks — drop the
    # `LBRACE property_hook_list RBRACE` tail before delegating.
    # p.slice indexes 0..len(p)-1; the last symbol is at len(p)-1.
    if p.slice[len(p) - 1].type == 'RBRACE' and p.slice[len(p) - 2].type == 'property_hook_list':
        parts = parts[:-3]
    # Fix 157c (CVE-2026-124444): capture the promotion modifiers BEFORE
    # stripping them — PHP 8 constructor promotion `private $_sql` is an
    # implicit `$this->_sql = $_sql` write, and the AST previously dropped
    # the visibility token entirely, making promoted params
    # indistinguishable from plain same-name params downstream.  Record the
    # first modifier on the FormalParameter node (promoted field, None for
    # non-promoted shapes).
    _promoted_157c = []
    while first_tok < len(parts) - 1 and isinstance(parts[first_tok], str) and parts[first_tok].lower() in (
            'public', 'protected', 'private', 'readonly'):
        _promoted_157c.append(parts[first_tok].lower())
        first_tok += 1
    shifted = [None] + parts[first_tok:]
    p[0] = _parse_parameter(shifted, p.lineno(1))
    if _promoted_157c:
        p[0].promoted = _promoted_157c[0]

def p_expr_variable(p):
    'expr : variable'
    p[0] = p[1]

def p_expr_assign(p):
    '''expr : variable EQUALS expr
            | variable EQUALS AND expr'''
    if len(p) == 5:
        p[0] = ast.Assignment(p[1], p[4], True, lineno=p.lineno(2))
    else:
        p[0] = ast.Assignment(p[1], p[3], False, lineno=p.lineno(2))

def p_expr_new(p):
    'expr : NEW class_name_reference ctor_arguments'
    p[0] = ast.New(p[2], p[3], lineno=p.lineno(1))

# PHP 8.4: new without parentheses
# Allow new expressions (with or without parentheses) to chain with :: 
# We add new_expr as a variable_class_name so it works with existing static_member/function_call rules
def p_variable_class_name_new_expr(p):
    '''variable_class_name : NEW class_name_reference ctor_arguments
                           | LPAREN NEW class_name_reference ctor_arguments RPAREN'''
    if len(p) == 4:
        p[0] = ast.New(p[2], p[3], lineno=p.lineno(1))
    else:
        p[0] = ast.New(p[3], p[4], lineno=p.lineno(2))

def p_expr_objectop(p):
    'expr : expr OBJECT_OPERATOR object_property method_or_not'
    name, _dims = p[3]
    # _dims may be non-empty for syntax like (new Foo())->bar[$key]
    # where object_property captures the array offset. Gracefully handle
    # by wrapping the property access in ArrayOffset/StringOffset nodes.
    params = p[4]
    if params is not None:
        result = ast.MethodCall(p[1], name, params, lineno=p.lineno(3))
    else:
        result = ast.ObjectProperty(p[1], name, lineno=p.lineno(3))
    for dim_type, dim_value, dim_lineno in _dims:
        if dim_type is ast.ArrayOffset:
            result = ast.ArrayOffset(result, dim_value, lineno=dim_lineno)
        else:
            result = ast.StringOffset(result, dim_value, lineno=dim_lineno)
    p[0] = result


def p_variable_expr_member_call_offset(p):
    # Fix 160 (CVE-2026-126431 OpenEMR corpus): `(new Foo())->bar($a, $b)['key']`
    # — array dereference on the result of a `->` member/method access whose
    # base is an expr-level chain (a parenthesised `new`, or PHP 8.4's bare
    # `new Foo()->bar()`).  `$obj->m()[k]` rides the variable-level chain
    # rules (member_chain → `variable LBRACKET dim_offset`), but a `new`-based
    # chain is built by p_expr_objectop at expr level, where the trailing `[`
    # had no production: EncounterccdadispatchTable.php:2063
    #   $row['code_text'] = (new CodeTypesService())->resolveCode($row['code'], $row['code_type'])['code_text'] ?? null;
    # died at the `[` and the whole 3700-line file never entered the graph.
    # Grammar-only admission.  In the `expr OBJECT_OPERATOR object_property
    # method_or_not .` state LBRACKET had no action (always a syntax error), so
    # the shift is conflict-free; ArrayOffset wraps the MethodCall /
    # ObjectProperty exactly like the `variable : variable LBRACKET ...` arm
    # does for `$obj->m()[k]`.  The rule is kept at expr level on purpose: a
    # first attempt reduced it to `variable` (`variable : expr OBJECT_OPERATOR
    # ...`), which adds `expr` to every state expecting a variable and LALR
    # merging then broke `foreach ($a as [$x, $y])` list destructuring plus 24
    # frozen-corpus files (hm-cms/misp/osticket/phplist/microweber) — the
    # pytest corpus gate caught it.  Continuations after the subscript ride
    # the existing expr rules (`?? null`, further `->`); a second subscript
    # directly on the result is not admitted (not in any corpus so far).
    'expr : expr OBJECT_OPERATOR object_property method_or_not LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(_build_member_chain(p[1], p[3], p[4], [], p.lineno(2)),
                           p[6], lineno=p.lineno(5))

def p_expr_nullsafe_objectop(p):
    'expr : expr NULLSAFE_OBJECT_OPERATOR object_property method_or_not'
    name, _dims = p[3]
    params = p[4]
    if params is not None:
        result = ast.NullsafeMethodCall(p[1], name, params, lineno=p.lineno(3))
    else:
        result = ast.NullsafeProperty(p[1], name, lineno=p.lineno(3))
    for dim_type, dim_value, dim_lineno in _dims:
        if dim_type is ast.ArrayOffset:
            result = ast.ArrayOffset(result, dim_value, lineno=dim_lineno)
        else:
            result = ast.StringOffset(result, dim_value, lineno=dim_lineno)
    p[0] = result

def p_class_name_reference(p):
    '''class_name_reference : class_name
                            | dynamic_class_name_reference
                            | anonymous_class'''
    p[0] = p[1]

def p_anonymous_class(p):
    '''anonymous_class : CLASS extends_from implements_list LBRACE class_statement_list RBRACE ctor_arguments
                       | CLASS LPAREN function_call_parameter_list RPAREN LBRACE class_statement_list RBRACE ctor_arguments
                       | CLASS LPAREN function_call_parameter_list RPAREN extends_from implements_list LBRACE class_statement_list RBRACE ctor_arguments'''
    if len(p) == 8:
        # CLASS extends_from implements_list LBRACE class_statement_list RBRACE ctor_arguments
        traits = []
        stmts = []
        for s in p[5]:
            if isinstance(s, ast.TraitUse):
                traits.append(s)
            else:
                stmts.append(s)
        p[0] = ast.AnonymousClass(p[2], p[3], traits, stmts, p[7], lineno=p.lineno(1))
    elif len(p) == 11:
        # Fix 54: `new class ($args) extends P implements I {}` —
        # constructor args AND heritage (MariaDbPlatform corpus file).
        traits = []
        stmts = []
        for s in p[8]:
            if isinstance(s, ast.TraitUse):
                traits.append(s)
            else:
                stmts.append(s)
        p[0] = ast.AnonymousClass(p[5], p[6], traits, stmts, p[10], lineno=p.lineno(1))
    else:
        # CLASS LPAREN function_call_parameter_list RPAREN LBRACE class_statement_list RBRACE ctor_arguments
        traits = []
        stmts = []
        for s in p[6]:
            if isinstance(s, ast.TraitUse):
                traits.append(s)
            else:
                stmts.append(s)
        p[0] = ast.AnonymousClass(None, None, traits, stmts, p[8], lineno=p.lineno(1))

def p_class_name(p):
    '''class_name : namespace_name
                  | NS_SEPARATOR namespace_name
                  | NAMESPACE NS_SEPARATOR namespace_name'''
    if len(p) == 2:
        p[0] = p[1]
    elif len(p) == 3:
        p[0] = p[1] + p[2]
    else:
        p[0] = p[1] + p[2] + p[3]

def p_class_name_static(p):
    'class_name : STATIC'
    p[0] = p[1].lower()

def p_dynamic_class_name_reference(p):
    '''dynamic_class_name_reference : simple_indirect_reference OBJECT_OPERATOR object_property dynamic_class_name_variable_properties
                                    | simple_indirect_reference'''
    # Fix 108 (CVE-2026-44381 MISP corpus): the base is
    # `simple_indirect_reference`, NOT `base_variable`.  base_variable
    # carries the static_member arm, and static_member → variable_class_name
    # → member_chain → bvwfc → function_call drags `namespace_name LPAREN`
    # into the NEW-context closure — `new CakeResponse()` then shifts into
    # the function_call dead end on LPAREN (D6 spy evidence).  No corpus
    # instance of `new $x::static` exists, so losing static_member as a
    # NEW base costs nothing.
    if len(p) == 5:
        name, dims = p[3]
        p[0] = ast.ObjectProperty(p[1], name, lineno=p.lineno(2))
        for class_, dim, lineno in dims:
            p[0] = class_(p[0], dim, lineno=lineno)
        for name, dims in p[4]:
            p[0] = ast.ObjectProperty(p[0], name, lineno=p.lineno(2))
            for class_, dim, lineno in dims:
                p[0] = class_(p[0], dim, lineno=lineno)
    else:
        p[0] = p[1]

def p_dynamic_class_name_variable_properties(p):
    '''dynamic_class_name_variable_properties : dynamic_class_name_variable_properties dynamic_class_name_variable_property
                                              | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_dynamic_class_name_variable_property(p):
    'dynamic_class_name_variable_property : OBJECT_OPERATOR object_property'
    p[0] = p[2]

def p_ctor_arguments(p):
    '''ctor_arguments : LPAREN function_call_parameter_list RPAREN
                      | empty'''
    if len(p) == 4:
        p[0] = p[2]
    else:
        p[0] = []

def p_expr_clone(p):
    '''expr : CLONE expr
            | CLONE LPAREN expr COMMA expr RPAREN'''
    if len(p) == 3:
        p[0] = ast.Clone(p[2], lineno=p.lineno(1))
    else:
        # PHP 8.5: clone($obj, ['prop' => $val])
        p[0] = ast.CloneWith(p[3], p[5], lineno=p.lineno(1))

# PHP 8.5: Pipe operator
def p_expr_pipe(p):
    'expr : expr PIPE expr'
    p[0] = ast.Pipe(p[1], p[3], lineno=p.lineno(2))

def p_expr_list_assign(p):
    'expr : LIST LPAREN assignment_list RPAREN EQUALS expr'
    p[0] = ast.ListAssignment(p[3], p[6], lineno=p.lineno(1))

def p_expr_array_destructuring_assign(p):
    'expr : array_literal EQUALS expr'
    arr = p[1]
    nodes = []
    for elem in (arr.nodes or []):
        if elem is None:
            nodes.append(None)
        elif isinstance(elem, ast.ArrayElement):
            nodes.append(elem.value)
        else:
            nodes.append(elem)
    p[0] = ast.ListAssignment(nodes, p[3], lineno=p.lineno(2))

def p_assignment_list(p):
    '''assignment_list : assignment_list COMMA assignment_list_element
                       | assignment_list_element'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_assignment_list_element(p):
    '''assignment_list_element : variable
                               | empty
                               | LIST LPAREN assignment_list RPAREN'''
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = p[3]

def p_member_chain(p):
    # Fix 108 (CVE-2026-44381 MISP corpus): hoisted member chain — the
    # `variable` first arm isolated as its own nonterminal so `variable`
    # and `variable_class_name` can both derive it without two rules
    # sharing an identical full RHS (identical RHS = reduce/reduce decided
    # by definition order, silently killing one arm).  The base is
    # `base_variable`: with `base_variable_with_function_calls` instead,
    # function_call/expr items enter the const/property-initializer
    # closure and `(1) + 2` / `(1 + 2)` static exprs die at PLUS/SEMI
    # (R1b/R2a bisect, azuracast/codeigniter4 corpus).  The two hazards a
    # base_variable base used to carry are fixed elsewhere: the
    # `new $this->cls()` ctor-paren steal and the `new CakeResponse()`
    # LPAREN dead end both came through dynamic_class_name_reference's
    # base, cut in p_dynamic_class_name_reference.  Call-based chains
    # (`C::f()->g()[0]`) live in call_member_chain instead: a function_call
    # base HERE would reach variable_class_name → class_constant →
    # static_scalar and poison every const/property initializer closure
    # (`(1) + 2` dies at PLUS — R1b bisect).  `variable` itself is
    # unreachable from static contexts (variable_without_objects :
    # simple_indirect_reference only), so call_member_chain under
    # `variable` is poison-free.
    'member_chain : base_variable OBJECT_OPERATOR object_property method_or_not variable_properties'
    p[0] = _build_member_chain(p[1], p[3], p[4], p[5], p.lineno(2))

def p_call_member_chain(p):
    # Fix 108 (CVE-2026-44381 MISP corpus): `C::f()->g()` /
    # `static::autoloader()->getNamespace('X')[0]` — a call result chained
    # with -> accesses.  2.2.8 handled this via variable's
    # base_variable_with_function_calls base; hoisting requires a separate
    # nonterminal so member_chain stays function-call-free for
    # variable_class_name / class_constant consumers (see p_member_chain).
    'call_member_chain : function_call OBJECT_OPERATOR object_property method_or_not variable_properties'
    p[0] = _build_member_chain(p[1], p[3], p[4], p[5], p.lineno(2))

def p_variable(p):
    '''variable : member_chain
                | call_member_chain
                | base_variable_with_function_calls'''
    p[0] = p[1]
    # Fix 107's `$chain::class` no longer has a dedicated production here:
    # with Fix 108 the chain reduces to variable_class_name on a `::`
    # lookahead and static_member's `variable_class_name DOUBLE_COLON CLASS`
    # arm produces the same MagicConstant('::class', chain) node.  Keeping
    # a DOUBLE_COLON alternative inside `variable` made `::` a shift token
    # in the chain state, blocking the variable_class_name reduction.

def _build_member_chain(base, prop, params, more_props, lineno):
    name, dims = prop
    if params is not None:
        node = ast.MethodCall(base, name, params, lineno=lineno)
    else:
        node = ast.ObjectProperty(base, name, lineno=lineno)
    for class_, dim, dim_lineno in dims:
        node = class_(node, dim, lineno=dim_lineno)
    for (name, dims), params in more_props:
        if params is not None:
            node = ast.MethodCall(node, name, params, lineno=lineno)
        else:
            node = ast.ObjectProperty(node, name, lineno=lineno)
        for class_, dim, dim_lineno in dims:
            node = class_(node, dim, lineno=dim_lineno)
    return node

def p_base_variable_with_function_calls(p):
    '''base_variable_with_function_calls : base_variable
                                         | function_call'''
    p[0] = p[1]

def p_function_call(p):
    '''function_call : namespace_name LPAREN function_call_parameter_list RPAREN
                     | NS_SEPARATOR namespace_name LPAREN function_call_parameter_list RPAREN
                     | NAMESPACE NS_SEPARATOR namespace_name LPAREN function_call_parameter_list RPAREN'''
    if len(p) == 5:
        p[0] = ast.FunctionCall(p[1], p[3], lineno=p.lineno(2))
    elif len(p) == 6:
        p[0] = ast.FunctionCall(p[1] + p[2], p[4], lineno=p.lineno(1))
    else:
        p[0] = ast.FunctionCall(p[1] + p[2] + p[3], p[5], lineno=p.lineno(1))

def p_function_call_static(p):
    '''function_call : class_name DOUBLE_COLON STRING LPAREN function_call_parameter_list RPAREN
                     | class_name DOUBLE_COLON variable_without_objects LPAREN function_call_parameter_list RPAREN
                     | variable_class_name DOUBLE_COLON STRING LPAREN function_call_parameter_list RPAREN
                     | variable_class_name DOUBLE_COLON variable_without_objects LPAREN function_call_parameter_list RPAREN
                     | class_name DOUBLE_COLON reserved_method_name LPAREN function_call_parameter_list RPAREN
                     | class_name DOUBLE_COLON MATCH LPAREN function_call_parameter_list RPAREN
                     | variable_class_name DOUBLE_COLON MATCH LPAREN function_call_parameter_list RPAREN
                     | variable_class_name DOUBLE_COLON reserved_method_name LPAREN function_call_parameter_list RPAREN'''
    p[0] = ast.StaticMethodCall(p[1], p[3], p[5], lineno=p.lineno(2))

def p_reserved_method_name(p):
    '''reserved_method_name : LIST
                            | CLASS
                            | CONST
                            | DEFAULT
                            | ARRAY
                            | EMPTY
                            | ISSET
                            | UNSET
                            | ECHO
                            | PRINT
                            | EVAL
                            | MATCH
                            | ENUM
                            | FROM
                            | FN
                            | FUNCTION
                            | USE
                            | STATIC
                            | GLOBAL
                            | NEW
                            | PUBLIC
                            | PRIVATE
                            | PROTECTED
                            | VAR
                            | DO
                            | IF
                            | ELSE
                            | WHILE
                            | FOR
                            | FOREACH
                            | SWITCH
                            | CASE
                            | BREAK
                            | CONTINUE
                            | RETURN
                            | THROW
                            | TRY
                            | CATCH
                            | FINALLY
                            | INSTANCEOF
                            | EXTENDS
                            | IMPLEMENTS
                            | NAMESPACE
                            | TRAIT
                            | INTERFACE
                            | ABSTRACT
                            | FINAL
                            | GOTO
                            | DECLARE
                            | INCLUDE
                            | INCLUDE_ONCE
                            | REQUIRE
                            | REQUIRE_ONCE'''
    # PHP 7.0+ allows reserved keywords as method names.  Enum-backed
    # factories and utility classes use them liberally: `Class::default()`
    # (HlsStreamProfiles), `Types::array()` / `Types::string()` — both
    # heavily used by the CVE-2026-121429 AzuraCast corpus.
    p[0] = p[1]

def p_function_call_static_dynamic_name(p):
    '''function_call : class_name DOUBLE_COLON LBRACE expr RBRACE LPAREN function_call_parameter_list RPAREN
                     | variable_class_name DOUBLE_COLON LBRACE expr RBRACE LPAREN function_call_parameter_list RPAREN'''
    p[0] = ast.StaticMethodCall(p[1], p[4], p[7], lineno=p.lineno(2))

def p_function_call_variable(p):
    '''function_call : variable_without_objects LPAREN function_call_parameter_list RPAREN
                     | LPAREN expr RPAREN LPAREN function_call_parameter_list RPAREN
                     | variable_without_objects LPAREN ELLIPSIS RPAREN
                     | LPAREN expr RPAREN LPAREN ELLIPSIS RPAREN'''
    # Fix 54: first-class callable syntax on a plain variable, `$c(...)` —
    # PHP 8.1 (DecoratedEntityManager in the CVE-2026-121429 corpus).
    if p.slice[2].type == 'ELLIPSIS':
        if len(p) == 5:
            p[0] = ast.FirstClassCallable(p[1], lineno=p.lineno(1))
        else:
            p[0] = ast.FirstClassCallable(p[2], lineno=p.lineno(3))
        return
    if len(p) == 5:
        p[0] = ast.FunctionCall(p[1], p[3], lineno=p.lineno(2))
    else:
        p[0] = ast.FunctionCall(p[2], p[5], lineno=p.lineno(4))

def p_function_call_backtick_shell_exec(p):
    'function_call : BACKTICK encaps_list BACKTICK'
    p[0] = ast.FunctionCall('shell_exec', [ast.Parameter(p[2], False)], lineno=p.lineno(1))

def p_function_call_first_class_callable(p):
    '''function_call : namespace_name LPAREN ELLIPSIS RPAREN
                     | NS_SEPARATOR namespace_name LPAREN ELLIPSIS RPAREN'''
    if len(p) == 5:
        p[0] = ast.FirstClassCallable(p[1], lineno=p.lineno(1))
    else:
        p[0] = ast.FirstClassCallable(p[1] + p[2], lineno=p.lineno(1))

def p_function_call_first_class_callable_static(p):
    '''function_call : class_name DOUBLE_COLON STRING LPAREN ELLIPSIS RPAREN
                     | variable_class_name DOUBLE_COLON STRING LPAREN ELLIPSIS RPAREN'''
    p[0] = ast.FirstClassCallable(ast.StaticProperty(p[1], p[3], lineno=p.lineno(2)),
                                  lineno=p.lineno(1))

def p_method_or_not(p):
    '''method_or_not : LPAREN function_call_parameter_list RPAREN
                     | LPAREN ELLIPSIS RPAREN
                     | empty'''
    if len(p) == 4:
        if p.slice[2].type == 'ELLIPSIS':
            p[0] = [ast.Parameter(ast.FirstClassCallable(None, lineno=p.lineno(2)), False)]
        else:
            p[0] = p[2]

def p_variable_properties(p):
    '''variable_properties : variable_properties variable_property
                           | empty'''
    if len(p) == 3:
        p[0] = p[1] + [p[2]]
    else:
        p[0] = []

def p_variable_property(p):
    'variable_property : OBJECT_OPERATOR object_property method_or_not'
    p[0] = (p[2], p[3])

def p_base_variable(p):
    '''base_variable : simple_indirect_reference
                     | static_member'''
    p[0] = p[1]

def p_simple_indirect_reference(p):
    '''simple_indirect_reference : DOLLAR simple_indirect_reference
                                 | reference_variable'''
    if len(p) == 3:
        p[0] = ast.Variable(p[2], lineno=p.lineno(1))
    else:
        p[0] = p[1]

def p_static_member(p):
    '''static_member : class_name DOUBLE_COLON variable_without_objects
                     | variable_class_name DOUBLE_COLON variable_without_objects
                     | class_name DOUBLE_COLON LBRACE expr RBRACE
                     | variable_class_name DOUBLE_COLON LBRACE expr RBRACE
                     | class_name DOUBLE_COLON CLASS
                     | variable_class_name DOUBLE_COLON CLASS
                     | class_name DOUBLE_COLON MATCH
                     | variable_class_name DOUBLE_COLON MATCH'''
    # Fix 52-4b: Class::match(...) — 'match' is a valid static method
    # name (Route::match); the lexer tokenizes it as MATCH.
    if len(p) == 4:
        if p.slice[3].type == 'CLASS':
            # A::class evaluates to the string 'A' in PHP;
            # for dynamic class names ($x::class), use MagicConstant
            if hasattr(p[1], 'name') and not isinstance(p[1], str):
                p[0] = ast.MagicConstant('::class', p[1], lineno=p.lineno(3))
            else:
                p[0] = p[1]
        else:
            p[0] = ast.StaticProperty(p[1], p[3], lineno=p.lineno(2))
    else:
        p[0] = ast.StaticProperty(p[1], p[4], lineno=p.lineno(2))

def p_variable_class_name(p):
    '''variable_class_name : reference_variable
                           | member_chain
                           | LPAREN expr RPAREN'''
    # Fix 108 (CVE-2026-44381 MISP corpus): PHP 8.0 `$obj::CONST` /
    # `$this->Prop::CONST` / `$this->A->B::CONST` — a member chain used as
    # the left side of a static access.  In the member_chain-complete
    # state DOUBLE_COLON is only in FOLLOW(variable_class_name) (nothing
    # puts a `variable` before `::`), so the two identical-RHS reductions
    # (`variable : member_chain` / this arm) partition cleanly by
    # lookahead: `::` → variable_class_name, everything else → variable.
    # The NEW-context LPAREN poison this arm used to open (member_chain →
    # bvwfc → function_call) is cut one level up, in
    # p_dynamic_class_name_reference (simple_indirect_reference base).
    #
    # Fix 157a (CVE-2026-124444 OpenEMR/Phreeze corpus): PHP 8.0 dynamic
    # class-name resolution — any parenthesized expression may be the base
    # of `::`: `($objectclass . "Map")::GetFieldMaps()`
    # (portal/patient/fwk/.../Phreezer.php:708, the Phreeze ORM hub whose
    # SyntaxError silently excised the whole ORM from the graph).  The
    # same lookahead-partition argument as Fix 108 applies at the
    # `LPAREN expr RPAREN .` state: no production puts DOUBLE_COLON
    # directly after an expr, so `::` reduces this arm while every other
    # lookahead reduces `expr : LPAREN expr RPAREN`.  Fix 54's
    # `function_call : LPAREN expr RPAREN LPAREN ...` already proved that
    # state merges without conflict.  All eight `::` consumers
    # (function_call static/brace/ellipsis arms, static_member, and
    # class_constant) route through variable_class_name, so a single arm
    # covers `(expr)::method()`, `(expr)::$prop`, `(expr)::CONST`,
    # `(expr)::{expr}()`, `(expr)::class`, `(expr)::match(...)` etc.  The
    # expression node itself becomes the StaticMethodCall /
    # StaticProperty / MagicConstant class operand, exactly like the
    # member_chain arm's node bases.
    if len(p) == 4:
        p[0] = p[2]
    else:
        p[0] = p[1]

def p_variable_array_offset(p):
    'variable : variable LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(p[1], p[3], lineno=p.lineno(2))

def p_variable_array_literal_offset(p):
    # Fix 108 (CVE-2026-44381 MISP corpus): `array('a','b')[$i]` — direct
    # subscript on an array() literal (PHP 5.5+ dereferencable syntax;
    # FeedsController.php:1090).  Grammar-only admission; ArrayOffset wraps
    # the literal exactly like the (expr)[...] form of Fix 54.
    'variable : ARRAY LPAREN array_pair_list RPAREN LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(ast.Array(p[3], lineno=p.lineno(1)), p[6],
                           lineno=p.lineno(5))

def p_variable_class_constant_offset(p):
    # Fix 52: Class::CONST['key'] — class-constant array dereference
    # (PHP 5.5+). class_constant is a scalar here, so the plain
    # variable-offset rule cannot reach it; wrap as ArrayOffset(StaticProperty)
    'variable : class_constant LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(p[1], p[3], lineno=p.lineno(2))

def p_variable_constant_offset(p):
    # Fix 121 (CVE-2026-111215 pfSense corpus): bare constant array
    # dereference — `PFCONFIG_CATEGORIES[$rule['force_category']]` in
    # isset(), `PFCONFIG_ETHERNET_CAPTIVE_PORTAL['id']` as a call arg,
    # `PFCONFIG_OPTION_LIMITS['id']` as an array-literal key, and the
    # bareword nested form `index_mark['utf8']['last']` (nested second
    # level rides the existing `variable : variable LBRACKET ...` arm).
    # The base is the same namespace_name→Constant lookup the
    # `scalar : namespace_name` rule produces, so ArrayOffset(Constant)
    # matches the established shape.
    'variable : namespace_name LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(ast.Constant(p[1], lineno=p.lineno(1)), p[3],
                          lineno=p.lineno(2))

def p_variable_call_result_offset(p):
    # Fix 54: `(f($x))[0]` / `(new C)[0]` — subscripting a parenthesised
    # expression (function-call result dereference, PHP 7+).  Grammar-only
    # admission; ArrayOffset carries the inner expr.
    'variable : LPAREN expr RPAREN LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(p[2], p[4], lineno=p.lineno(4))

def p_reference_variable_array_offset(p):
    'reference_variable : reference_variable LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(p[1], p[3], lineno=p.lineno(2))

def p_reference_variable_string_offset(p):
    'reference_variable : reference_variable LBRACE expr RBRACE'
    p[0] = ast.StringOffset(p[1], p[3], lineno=p.lineno(2))

def p_reference_variable_compound_variable(p):
    'reference_variable : compound_variable'
    p[0] = p[1]

def p_expr_string_offset(p):
    'expr : expr LBRACE dim_offset RBRACE'
    p[0] = ast.StringOffset(p[1], p[3], lineno=p.lineno(2))

def p_compound_variable(p):
    '''compound_variable : VARIABLE
                         | DOLLAR LBRACE expr RBRACE'''
    if len(p) == 2:
        p[0] = ast.Variable(p[1], lineno=p.lineno(1))
    else:
        p[0] = ast.Variable(p[3], lineno=p.lineno(1))

def p_dim_offset(p):
    '''dim_offset : expr
                  | empty'''
    p[0] = p[1]

def p_object_property(p):
    '''object_property : variable_name object_dim_list
                       | variable_without_objects'''
    if len(p) == 3:
        p[0] = (p[1], p[2])
    else:
        p[0] = (p[1], [])

def p_object_dim_list_empty(p):
    'object_dim_list : empty'
    p[0] = []

def p_object_dim_list_array_offset(p):
    'object_dim_list : object_dim_list LBRACKET dim_offset RBRACKET'
    p[0] = p[1] + [(ast.ArrayOffset, p[3], p.lineno(2))]

def p_object_dim_list_string_offset(p):
    'object_dim_list : object_dim_list LBRACE expr RBRACE'
    p[0] = p[1] + [(ast.StringOffset, p[3], p.lineno(2))]

def p_variable_name(p):
    '''variable_name : STRING
                     | LBRACE expr RBRACE
                     | LIST
                     | CLASS
                     | CONST
                     | DEFAULT
                     | ARRAY
                     | EMPTY
                     | ISSET
                     | UNSET
                     | ECHO
                     | PRINT
                     | EVAL
                     | MATCH
                     | ENUM
                     | FROM
                     | FN
                     | NAMESPACE
                     | DIE
                     | EXIT'''
    # Fix 108 (CVE-2026-44381 MISP corpus): member/method names may be
    # reserved words (PHP 7.0+): `$x->from(...)`, `$route->match(...)`,
    # `Set::enum()`.  Only appears after OBJECT_OPERATOR, so the statement
    #-level uses of these tokens (MATCH expr, YIELD FROM) are unaffected.
    if len(p) == 2:
        p[0] = p[1]
    else:
        p[0] = p[2]

def p_variable_without_objects(p):
    'variable_without_objects : simple_indirect_reference'
    p[0] = p[1]

def p_expr_scalar(p):
    'expr : scalar'
    p[0] = p[1]

def p_expr_array(p):
    '''expr : ARRAY LPAREN array_pair_list RPAREN
            | array_literal'''
    if len(p) == 5:
        contents = p[3]
    else:
        p[0] = p[1]
        return

    p[0] = ast.Array(contents, lineno=p.lineno(1))

def p_array_literal(p):
    'array_literal : LBRACKET array_pair_list RBRACKET'
    p[0] = ast.Array(p[2], lineno=p.lineno(1))

def p_expr_array_literal_offset(p):
    # Fix 161 (CVE-2026-126431 OpenEMR corpus): `[...][$k]` — a direct
    # subscript on a short-array literal (PHP 5.5+ dereferencable syntax):
    #   FhirMedicationService.php:122-123
    #       [... '12' => ['puff', 'C42944']
    #       ][$dataRecord['form']] ?? ['', ''];
    # The `array(...)[...]` form rides `variable : ARRAY LPAREN ... LBRACKET
    # dim_offset RBRACKET` (Fix 108); the short form had no production and the
    # file died at the second `[`.  Grammar-only admission, kept at expr level
    # like Fix 160 (a `variable`-level rule would put `[`-led exprs into every
    # variable state and LALR-merge with list destructuring).  In the
    # `expr : array_literal .` state the only other action was the EQUALS
    # shift of list assignment, so the LBRACKET shift is conflict-free.
    # ArrayOffset wraps the literal exactly like the `array()` form does.
    'expr : array_literal LBRACKET dim_offset RBRACKET'
    p[0] = ast.ArrayOffset(p[1], p[3], lineno=p.lineno(2))

def p_array_pair_list(p):
    '''array_pair_list : empty
                       | non_empty_array_pair_list possible_comma'''
    if len(p) == 2:
        p[0] = []
    else:
        p[0] = p[1]

def p_non_empty_array_pair_list_hole(p):
    # Fix 52-6: destructuring holes - [$a, , $b] (PHP 7.1+).  Emit None
    # for empty slots, same as the leading-comma rule.
    '''non_empty_array_pair_list : non_empty_array_pair_list COMMA
                                 | COMMA'''
    if len(p) == 3:
        p[0] = p[1] + [None]
    else:
        p[0] = [None]


def p_non_empty_array_pair_list_item(p):
    '''non_empty_array_pair_list : non_empty_array_pair_list COMMA AND variable
                                 | non_empty_array_pair_list COMMA expr
                                 | AND variable
                                 | expr'''
    if len(p) == 5:
        p[0] = p[1] + [ast.ArrayElement(None, p[4], True, lineno=p.lineno(2))]
    elif len(p) == 4:
        p[0] = p[1] + [ast.ArrayElement(None, p[3], False, lineno=p.lineno(2))]
    elif len(p) == 3:
        p[0] = [ast.ArrayElement(None, p[2], True, lineno=p.lineno(1))]
    else:
        p[0] = [ast.ArrayElement(None, p[1], False, lineno=p.lineno(1))]

def p_non_empty_array_pair_list_leading_comma(p):
    '''non_empty_array_pair_list : COMMA expr
                                 | COMMA AND variable'''
    if len(p) == 3:
        p[0] = [None, ast.ArrayElement(None, p[2], False, lineno=p.lineno(1))]
    else:
        p[0] = [None, ast.ArrayElement(None, p[3], True, lineno=p.lineno(1))]

def p_non_empty_array_pair_list_spread(p):
    'non_empty_array_pair_list : non_empty_array_pair_list COMMA ELLIPSIS expr'
    p[0] = p[1] + [ast.ArrayElement(None, p[4], True, lineno=p.lineno(2))]

def p_non_empty_array_pair_list_spread_single(p):
    'non_empty_array_pair_list : ELLIPSIS expr'
    p[0] = [ast.ArrayElement(None, p[2], True, lineno=p.lineno(1))]

def p_non_empty_array_pair_list_pair(p):
    '''non_empty_array_pair_list : non_empty_array_pair_list COMMA expr DOUBLE_ARROW AND variable
                                 | non_empty_array_pair_list COMMA expr DOUBLE_ARROW expr
                                 | expr DOUBLE_ARROW AND variable
                                 | expr DOUBLE_ARROW expr'''
    if len(p) == 7:
        p[0] = p[1] + [ast.ArrayElement(p[3], p[6], True, lineno=p.lineno(2))]
    elif len(p) == 6:
        p[0] = p[1] + [ast.ArrayElement(p[3], p[5], False, lineno=p.lineno(2))]
    elif len(p) == 5:
        p[0] = [ast.ArrayElement(p[1], p[4], True, lineno=p.lineno(2))]
    else:
        p[0] = [ast.ArrayElement(p[1], p[3], False, lineno=p.lineno(2))]

def p_possible_comma(p):
    '''possible_comma : empty
                      | COMMA'''
    pass

def p_function_call_parameter_list(p):
    '''function_call_parameter_list : function_call_parameter_list COMMA function_call_parameter
                                    | function_call_parameter'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_function_call_parameter_list_trailing_comma(p):
    # Fix 52b: trailing comma in call arguments (PHP 7.3+):
    # f($a, $b,) — the list ends with COMMA before RPAREN.
    '''function_call_parameter_list : function_call_parameter_list COMMA'''
    p[0] = p[1]

def p_function_call_parameter_list_empty(p):
    'function_call_parameter_list : empty'
    p[0] = []

def p_function_call_parameter(p):
    '''function_call_parameter : expr
                               | AND variable'''
    if len(p) == 2:
        p[0] = ast.Parameter(p[1], False, lineno=p.lineno(1))
    else:
        p[0] = ast.Parameter(p[2], True, lineno=p.lineno(1))

def p_function_call_parameter_named(p):
    '''function_call_parameter : STRING COLON expr
                               | ARRAY COLON expr
                               | GLOBAL COLON expr
                               | STATIC COLON expr
                               | DEFAULT COLON expr
                               | LIST COLON expr
                               | MATCH COLON expr
                               | ENUM COLON expr
                               | FN COLON expr
                               | FROM COLON expr
                               | VAR COLON expr
                               | FUNCTION COLON expr
                               | CONST COLON expr
                               | UNSET COLON expr
                               | ISSET COLON expr
                               | EMPTY COLON expr
                               | NEW COLON expr
                               | CLONE COLON expr
                               | ECHO COLON expr
                               | PRINT COLON expr
                               | MIXED COLON expr
                               | NEVER COLON expr
                               | CLASS COLON expr'''
    # PHP 8.0 allows reserved keywords as named-argument labels (e.g.
    # `new UserGlobals(global: $g)` in the CVE-2026-121429 AzuraCast
    # corpus).  Admit the common ones the lexer tokenizes beyond STRING.
    # Fix 107: `class:` label (OpenEMR sl_eob_process.php getDetailLine(
    # class: 'olddetail', ...) — CVE-2026-126482 corpus).
    p[0] = ast.NamedParameter(p[1], p[3], False, lineno=p.lineno(1))

def p_function_call_parameter_named_ref(p):
    '''function_call_parameter : STRING COLON AND variable
                               | ARRAY COLON AND variable
                               | GLOBAL COLON AND variable
                               | STATIC COLON AND variable
                               | DEFAULT COLON AND variable
                               | LIST COLON AND variable
                               | MATCH COLON AND variable
                               | ENUM COLON AND variable
                               | FN COLON AND variable
                               | FROM COLON AND variable
                               | VAR COLON AND variable
                               | FUNCTION COLON AND variable
                               | CONST COLON AND variable
                               | UNSET COLON AND variable
                               | ISSET COLON AND variable
                               | EMPTY COLON AND variable
                               | NEW COLON AND variable
                               | CLONE COLON AND variable
                               | ECHO COLON AND variable
                               | PRINT COLON AND variable
                               | MIXED COLON AND variable
                               | NEVER COLON AND variable
                               | CLASS COLON AND variable'''
    p[0] = ast.NamedParameter(p[1], p[4], True, lineno=p.lineno(1))

def p_expr_function(p):
    '''expr : FUNCTION is_reference LPAREN parameter_list RPAREN lexical_vars LBRACE inner_statement_list RBRACE
            | STATIC FUNCTION is_reference LPAREN parameter_list RPAREN lexical_vars LBRACE inner_statement_list RBRACE
            | FUNCTION is_reference LPAREN parameter_list RPAREN optional_return_type lexical_vars LBRACE inner_statement_list RBRACE
            | STATIC FUNCTION is_reference LPAREN parameter_list RPAREN optional_return_type lexical_vars LBRACE inner_statement_list RBRACE
            | FUNCTION is_reference LPAREN parameter_list RPAREN lexical_vars optional_return_type LBRACE inner_statement_list RBRACE
            | STATIC FUNCTION is_reference LPAREN parameter_list RPAREN lexical_vars optional_return_type LBRACE inner_statement_list RBRACE'''
    # Fix 52-3: closures may declare a return type (function (): void {}).
    # Fix 54: PHP syntax is `function () use ($x): T {}` — the return type
    # comes AFTER the use-clause.  The earlier Fix 52-3 production put it
    # before (wrong order); keep it for backwards tolerance but add the
    # correct one (AzuraCast closures: `static function ($var) use ($c): void {}`).
    if len(p) == 10:
        # FUNCTION ( params ) use-vars { body } — no return type
        p[0] = ast.Closure(p[4], p[6], p[8], p[2], lineno=p.lineno(1))
    elif len(p) == 11:
        # FUNCTION ( params ) ?return_type ?use-vars { body } — either order;
        # distinguish by which slot holds lexical_vars (starts with USE).
        uses = p[6] if p.slice[6].type == 'lexical_vars' else p[7]
        p[0] = ast.Closure(p[4], uses, p[9], p[2], lineno=p.lineno(1))
    elif len(p) == 12:
        # STATIC FUNCTION ( params ) ?return_type ?use-vars { body }
        uses = p[7] if p.slice[7].type == 'lexical_vars' else p[8]
        p[0] = ast.Closure(p[5], uses, p[10], p[3], lineno=p.lineno(1))
    else:
        p[0] = ast.Closure(p[5], p[7], p[9], p[3], lineno=p.lineno(1))

def p_lexical_vars(p):
    '''lexical_vars : USE LPAREN lexical_var_list RPAREN
                    | empty'''
    if len(p) == 5:
        p[0] = p[3]
    else:
        p[0] = []

def p_lexical_var_list(p):
    '''lexical_var_list : lexical_var_list COMMA AND VARIABLE
                        | lexical_var_list COMMA VARIABLE
                        | AND VARIABLE
                        | VARIABLE'''
    if len(p) == 5:
        p[0] = p[1] + [ast.LexicalVariable(p[4], True, lineno=p.lineno(2))]
    elif len(p) == 4:
        p[0] = p[1] + [ast.LexicalVariable(p[3], False, lineno=p.lineno(2))]
    elif len(p) == 3:
        p[0] = [ast.LexicalVariable(p[2], True, lineno=p.lineno(1))]
    else:
        p[0] = [ast.LexicalVariable(p[1], False, lineno=p.lineno(1))]

def p_expr_assign_op(p):
    '''expr : variable PLUS_EQUAL expr
            | variable MINUS_EQUAL expr
            | variable MUL_EQUAL expr
            | variable DIV_EQUAL expr
            | variable CONCAT_EQUAL expr
            | variable MOD_EQUAL expr
            | variable AND_EQUAL expr
            | variable OR_EQUAL expr
            | variable XOR_EQUAL expr
            | variable SL_EQUAL expr
            | variable SR_EQUAL expr
            | variable COALESCE_EQUAL expr
            | variable POW_EQUAL expr'''
    p[0] = ast.AssignOp(p[2], p[1], p[3], lineno=p.lineno(2))

def p_function_call_parameter_ellipsis(p):
    'function_call_parameter : ELLIPSIS expr'
    p[0] = ast.Parameter(p[2], False, lineno=p.lineno(1))

def p_expr_arrow_function(p):
    '''expr : FN is_reference LPAREN parameter_list RPAREN optional_return_type DOUBLE_ARROW expr
            | STATIC FN is_reference LPAREN parameter_list RPAREN optional_return_type DOUBLE_ARROW expr'''
    if len(p) == 9:
        p[0] = ast.ArrowFunction(p[4], p[8], p[6], p[2], lineno=p.lineno(1))
    else:
        p[0] = ast.ArrowFunction(p[5], p[9], p[7], p[3], lineno=p.lineno(1))

def p_expr_binary_op(p):
    '''expr : expr BOOLEAN_AND expr
            | expr BOOLEAN_OR expr
            | expr LOGICAL_AND expr
            | expr LOGICAL_OR expr
            | expr LOGICAL_XOR expr
            | expr AND expr
            | expr OR expr
            | expr XOR expr
            | expr CONCAT expr
            | expr PLUS expr
            | expr MINUS expr
            | expr MUL expr
            | expr DIV expr
            | expr SL expr
            | expr SR expr
            | expr MOD expr
            | expr IS_IDENTICAL expr
            | expr IS_NOT_IDENTICAL expr
            | expr IS_EQUAL expr
            | expr IS_NOT_EQUAL expr
            | expr IS_SMALLER expr
            | expr IS_SMALLER_OR_EQUAL expr
            | expr IS_GREATER expr
            | expr IS_GREATER_OR_EQUAL expr
            | expr INSTANCEOF expr
            | expr INSTANCEOF STATIC
            | expr COALESCE expr
            | expr SPACESHIP expr
            | expr POW expr'''
    p[0] = ast.BinaryOp(p[2].lower(), p[1], p[3], lineno=p.lineno(2))

def p_expr_unary_op(p):
    '''expr : PLUS expr
            | MINUS expr
            | NOT expr
            | BOOLEAN_NOT expr'''
    p[0] = ast.UnaryOp(p[1], p[2], lineno=p.lineno(1))

def p_expr_ternary_op(p):
    'expr : expr QUESTION expr COLON expr %prec QUESTION'
    p[0] = ast.TernaryOp(p[1], p[3], p[5], lineno=p.lineno(2))

def p_expr_short_ternary_op(p):
    'expr : expr QUESTION COLON expr %prec QUESTION'
    p[0] = ast.TernaryOp(p[1], p[1], p[4], lineno=p.lineno(2))

def p_expr_pre_incdec(p):
    '''expr : INC variable
            | DEC variable'''
    p[0] = ast.PreIncDecOp(p[1], p[2], lineno=p.lineno(1))

def p_expr_post_incdec(p):
    '''expr : variable INC
            | variable DEC'''
    p[0] = ast.PostIncDecOp(p[2], p[1], lineno=p.lineno(2))

def p_expr_cast_int(p):
    'expr : INT_CAST expr'
    p[0] = ast.Cast('int', p[2], lineno=p.lineno(1))

def p_expr_cast_double(p):
    'expr : DOUBLE_CAST expr'
    p[0] = ast.Cast('double', p[2], lineno=p.lineno(1))

def p_expr_cast_string(p):
    'expr : STRING_CAST expr'
    p[0] = ast.Cast('string', p[2], lineno=p.lineno(1))

def p_expr_cast_array(p):
    'expr : ARRAY_CAST expr'
    p[0] = ast.Cast('array', p[2], lineno=p.lineno(1))

def p_expr_cast_object(p):
    'expr : OBJECT_CAST expr'
    p[0] = ast.Cast('object', p[2], lineno=p.lineno(1))

def p_expr_cast_bool(p):
    'expr : BOOL_CAST expr'
    p[0] = ast.Cast('bool', p[2], lineno=p.lineno(1))

def p_expr_cast_unset(p):
    'expr : UNSET_CAST expr'
    p[0] = ast.Cast('unset', p[2], lineno=p.lineno(1))

def p_expr_cast_binary(p):
    'expr : BINARY_CAST expr'
    p[0] = ast.Cast('binary', p[2], lineno=p.lineno(1))

# PHP 8.5: void cast
def p_expr_cast_void(p):
    'expr : VOID_CAST expr'
    p[0] = ast.VoidCast(p[2], lineno=p.lineno(1))

def p_expr_isset(p):
    'expr : ISSET LPAREN isset_variables RPAREN'
    p[0] = ast.IsSet(p[3], lineno=p.lineno(1))

def p_isset_variables(p):
    '''isset_variables : isset_variables COMMA variable
                       | variable'''
    if len(p) == 4:
        p[0] = p[1] + [p[3]]
    else:
        p[0] = [p[1]]

def p_expr_empty(p):
    'expr : EMPTY LPAREN expr RPAREN'
    p[0] = ast.Empty(p[3], lineno=p.lineno(1))

def p_expr_eval(p):
    'expr : EVAL LPAREN expr RPAREN'
    p[0] = ast.Eval(p[3], lineno=p.lineno(1))

def p_expr_include(p):
    'expr : INCLUDE expr'
    p[0] = ast.Include(p[2], False, lineno=p.lineno(1))

def p_expr_include_once(p):
    'expr : INCLUDE_ONCE expr'
    p[0] = ast.Include(p[2], True, lineno=p.lineno(1))

def p_expr_require(p):
    'expr : REQUIRE expr'
    p[0] = ast.Require(p[2], False, lineno=p.lineno(1))

def p_expr_require_once(p):
    'expr : REQUIRE_ONCE expr'
    p[0] = ast.Require(p[2], True, lineno=p.lineno(1))

def p_exit_or_die(p):
    '''exit_or_die : EXIT
                   | DIE'''
    p[0] = p[1]
    p.set_lineno(0, p.lineno(1))

def p_expr_exit(p):
    '''expr : exit_or_die
            | exit_or_die LPAREN RPAREN
            | exit_or_die LPAREN expr RPAREN'''
    # although they're treated the same in PHP itself, annotate the exit type
    # (die/exit) so that apps can create better user experience
    if len(p) == 5:
        p[0] = ast.Exit(p[3], p[1], lineno=p.lineno(1))
    else:
        p[0] = ast.Exit(None, p[1], lineno=p.lineno(1))

def p_expr_print(p):
    'expr : PRINT expr'
    p[0] = ast.Print(p[2], lineno=p.lineno(1))

def p_expr_silence(p):
    'expr : AT expr'
    p[0] = ast.Silence(p[2], lineno=p.lineno(1))

def p_expr_group(p):
    'expr : LPAREN expr RPAREN'
    p[0] = p[2]

def p_scalar(p):
    '''scalar : class_constant
              | common_scalar
              | QUOTE encaps_list QUOTE
              | STRING QUOTE encaps_list QUOTE
              | scalar_heredoc
              | nowdoc
              | class_name_constant'''
    if len(p) == 4:
        p[0] = p[2]
    elif len(p) == 5:
        if p[1] == 'b':
            p[0] = p[3]
    else:
        p[0] = p[1]

def p_scalar_heredoc(p):
    'scalar_heredoc : START_HEREDOC encaps_list END_HEREDOC'
    if isinstance(p[2], ast.BinaryOp):
        # due to how lexer works, the last operation is joining an unnecessary
        # newline character
        assert isinstance(p[2].right, string_type)
        p[2].right = p[2].right[:-1]
        if p[2].right:
            p[0] = p[2]
        else:
            p[0] = p[2].left
    else:
        # due to how lexer works, the last operation is joining an unnecessary
        # newline character
        p[0] = p[2][:-1]

def p_nowdoc(p):
    'nowdoc : START_NOWDOC nowdoc_text_content END_NOWDOC'
    # due to how lexer works, the last operation is joining an unnecessary
    # newline character
    p[0] = p[2][:-1]

def p_nowdoc_text_content(p):
    '''nowdoc_text_content : nowdoc_text_content ENCAPSED_AND_WHITESPACE
                           | empty'''
    if len(p) == 3:
        p[0] = p[1] + p[2]
    else:
        p[0] = ''

def p_scalar_string_varname(p):
    'scalar : STRING_VARNAME'
    p[0] = ast.Variable('$' + p[1], lineno=p.lineno(1))

def p_scalar_namespace_name(p):
    '''scalar : namespace_name
              | NS_SEPARATOR namespace_name
              | NAMESPACE NS_SEPARATOR namespace_name'''
    if len(p) == 2:
        p[0] = ast.Constant(p[1], lineno=p.lineno(1))
    elif len(p) == 3:
        p[0] = ast.Constant(p[1] + p[2], lineno=p.lineno(1))
    else:
        p[0] = ast.Constant(p[1] + p[2] + p[3], lineno=p.lineno(1))

def p_class_constant(p):
    '''class_constant : class_name DOUBLE_COLON STRING
                      | variable_class_name DOUBLE_COLON STRING
                      | class_name DOUBLE_COLON reserved_method_name
                      | variable_class_name DOUBLE_COLON reserved_method_name'''
    # Fix 54: enum cases named after reserved words — `Visibility::PUBLIC`,
    # `Level::Info` etc.  The name slot reuses reserved_method_name (LIST/
    # CLASS/CONST/DEFAULT/ARRAY/.../FROM), which PHP 7.0+ allows as
    # constant identifiers too.  `::class` keeps its own production
    # (p_class_name_constant) — when the LALR routes `A::class` here via
    # reserved_method_name's CLASS alternative, delegate to the
    # class_name_constant semantics (bare class name, no StaticProperty).
    if p.slice[3].type == 'reserved_method_name' and p[3] == 'class':
        if isinstance(p[1], str):
            # A::class — evaluates to the bare class-name string.
            p[0] = p[1]
        else:
            # Fix 108 (CVE-2026-44381): $x::class / $this->obj->prop::class
            # routed here via the variable_class_name arm — mirror
            # static_member's CLASS semantics (MagicConstant on the chain)
            # instead of dropping the `::class` wrapper.
            p[0] = ast.MagicConstant('::class', p[1], lineno=p.lineno(2))
    else:
        p[0] = ast.StaticProperty(p[1], p[3], lineno=p.lineno(2))

def p_common_scalar_lnumber(p):
    'common_scalar : LNUMBER'
    if p[1].startswith('0x') or p[1].startswith('0X'):
        p[0] = int(p[1], 16)
    elif p[1].startswith('0b') or p[1].startswith('0B'):
        p[0] = int(p[1], 2)
    elif p[1].startswith('0o') or p[1].startswith('0O'):
        # Fix 54: explicit octal literal (PHP 8.1+, `0o777`).
        p[0] = int(p[1][2:], 8)
    elif p[1].startswith('0') and len(p[1]) > 1 and all(c in '01234567' for c in p[1][1:]):
        p[0] = int(p[1], 8)
    elif p[1].startswith('0') and len(p[1]) > 1:
        # Invalid octal (e.g. 0987) - PHP 7+ treats as parse error, value 0
        p[0] = 0
    else:
        p[0] = int(p[1])

def p_common_scalar_dnumber(p):
    'common_scalar : DNUMBER'
    p[0] = float(p[1])

def p_common_scalar_string(p):
    '''common_scalar : CONSTANT_ENCAPSED_STRING
                     | STRING CONSTANT_ENCAPSED_STRING'''
    if len(p) == 3:
        if p[1] == 'b':
            p[0] = p[2][1:-1].replace("\\'", "'").replace('\\\\', '\\')
    else:
        p[0] = p[1][1:-1].replace("\\'", "'").replace('\\\\', '\\')

def p_common_scalar_magic_line(p):
    'common_scalar : LINE'
    p[0] = ast.MagicConstant(p[1].upper(), p.lineno(1), lineno=p.lineno(1))

def p_common_scalar_magic_file(p):
    'common_scalar : FILE'
    value = getattr(p.lexer, 'filename', None)
    p[0] = ast.MagicConstant(p[1].upper(), value, lineno=p.lineno(1))

def p_common_scalar_magic_dir(p):
    'common_scalar : DIR'
    value = getattr(p.lexer, 'filename', None)
    if value is not None:
        value = os.path.dirname(value)
    p[0] = ast.MagicConstant(p[1].upper(), value, lineno=p.lineno(1))

def p_common_scalar_magic_class(p):
    'common_scalar : CLASS_C'
    p[0] = ast.MagicConstant(p[1].upper(), None, lineno=p.lineno(1))

def p_common_scalar_magic_method(p):
    'common_scalar : METHOD_C'
    p[0] = ast.MagicConstant(p[1].upper(), None, lineno=p.lineno(1))

def p_common_scalar_magic_func(p):
    'common_scalar : FUNC_C'
    p[0] = ast.MagicConstant(p[1].upper(), None, lineno=p.lineno(1))

def p_common_scalar_magic_ns(p):
    'common_scalar : NS_C'
    p[0] = ast.MagicConstant(p[1].upper(), None, lineno=p.lineno(1))

def p_static_scalar(p):
    '''static_scalar : common_scalar
                     | class_constant
                     | QUOTE QUOTE
                     | QUOTE ENCAPSED_AND_WHITESPACE QUOTE
                     | static_heredoc
                     | nowdoc
                     | class_name_constant
                     | class_constant OBJECT_OPERATOR STRING'''
    if len(p) == 2:
        p[0] = p[1]
    elif len(p) == 3:
        p[0] = ''
    elif len(p) == 4 and p.slice[2].type == 'OBJECT_OPERATOR':
        # Fix 54: enum case property in const expressions —
        # `Level::Info->value` (TestWebhookMessage corpus).
        p[0] = ast.StaticProperty(p[1], p[3], lineno=p.lineno(2))
    else:
        p[0] = process_php_string_escapes(p[2])

def p_class_name_constant(p):
    'class_name_constant : class_name DOUBLE_COLON CLASS'
    # no special treatment needed - in practice php doesn't even check if the
    # class exists
    p[0] = p[1]

def p_static_heredoc(p):
    'static_heredoc : START_HEREDOC multiple_encapsed END_HEREDOC'
    # the last character is a newline because of how the lexer works, but it
    # doesn't belong in the result so drop it
    p[0] = p[2][:-1]

def p_multiple_encapsed(p):
    '''multiple_encapsed : multiple_encapsed ENCAPSED_AND_WHITESPACE
                         | empty'''
    if len(p) == 3:
        p[0] = p[1] + p[2]
    else:
        p[0] = ''

def p_static_scalar_namespace_name(p):
    '''static_scalar : namespace_name
                     | NS_SEPARATOR namespace_name
                     | NAMESPACE NS_SEPARATOR namespace_name'''
    if len(p) == 2:
        p[0] = ast.Constant(p[1], lineno=p.lineno(1))
    elif len(p) == 3:
        p[0] = ast.Constant(p[1] + p[2], lineno=p.lineno(1))
    else:
        p[0] = ast.Constant(p[1] + p[2] + p[3], lineno=p.lineno(1))

def p_static_scalar_unary_op(p):
    '''static_scalar : PLUS static_scalar
                     | MINUS static_scalar'''
    p[0] = ast.UnaryOp(p[1], p[2], lineno=p.lineno(1))

def p_static_scalar_concat(p):
    '''static_scalar : static_scalar CONCAT static_scalar'''
    p[0] = ast.BinaryOp('.', p[1], p[3], lineno=p.lineno(2))

def p_static_scalar_coalesce(p):
    # Fix 161 (CVE-2026-126431 OpenEMR corpus): `??` in constant expressions —
    # FhirObservation*PreferenceService.php:42
    #   private const LOINC_SYSTEM = FhirCodeSystemConstants::LOINC ?? 'http://loinc.org';
    # PHP 7+ admits the null-coalescing operator in const / parameter-default
    # expressions; static_scalar only knew `.` (plus unary +/-).  Mixed with
    # `.` the precedence table decides (COALESCE is ('right', COALESCE), the
    # CONCAT rule carries no level): `a . b ?? c` -> `(a . b) ?? c` and
    # `a ?? b . c` -> `a ?? (b . c)` — the shape the expr-level rules give and
    # the PHP shape (`.` binds tighter than `??`).
    'static_scalar : static_scalar COALESCE static_scalar'
    p[0] = ast.BinaryOp('??', p[1], p[3], lineno=p.lineno(2))

def p_static_scalar_array(p):
    '''static_scalar : ARRAY LPAREN static_array_pair_list RPAREN
                     | LBRACKET static_array_pair_list RBRACKET'''
    if len(p) == 5:
        contents = p[3]
    else:
        contents = p[2]
    p[0] = ast.Array(contents, lineno=p.lineno(1))

def p_static_array_pair_list(p):
    '''static_array_pair_list : empty
                              | static_non_empty_array_pair_list possible_comma'''
    if len(p) == 2:
        p[0] = []
    else:
        p[0] = p[1]

def p_static_non_empty_array_pair_list_item(p):
    '''static_non_empty_array_pair_list : static_non_empty_array_pair_list COMMA static_expr
                                        | static_expr'''
    if len(p) == 4:
        p[0] = p[1] + [ast.ArrayElement(None, p[3], False, lineno=p.lineno(2))]
    else:
        p[0] = [ast.ArrayElement(None, p[1], False, lineno=p.lineno(1))]

def p_static_non_empty_array_pair_list_pair(p):
    '''static_non_empty_array_pair_list : static_non_empty_array_pair_list COMMA static_scalar DOUBLE_ARROW static_expr
                                        | static_scalar DOUBLE_ARROW static_expr'''
    if len(p) == 6:
        p[0] = p[1] + [ast.ArrayElement(p[3], p[5], False, lineno=p.lineno(2))]
    else:
        p[0] = [ast.ArrayElement(p[1], p[3], False, lineno=p.lineno(2))]

def p_static_expr(p):
    '''static_expr : static_scalar
                   | static_expr BOOLEAN_AND static_expr
                   | static_expr BOOLEAN_OR static_expr
                   | static_expr LOGICAL_AND static_expr
                   | static_expr LOGICAL_OR static_expr
                   | static_expr LOGICAL_XOR static_expr
                   | static_expr AND static_expr
                   | static_expr OR static_expr
                   | static_expr XOR static_expr
                   | static_expr CONCAT static_expr
                   | static_expr PLUS static_expr
                   | static_expr MINUS static_expr
                   | static_expr MUL static_expr
                   | static_expr DIV static_expr
                   | static_expr SL static_expr
                   | static_expr SR static_expr
                   | static_expr MOD static_expr
                   | static_expr IS_IDENTICAL static_expr
                   | static_expr IS_NOT_IDENTICAL static_expr
                   | static_expr IS_EQUAL static_expr
                   | static_expr IS_NOT_EQUAL static_expr
                   | static_expr IS_SMALLER static_expr
                   | static_expr IS_SMALLER_OR_EQUAL static_expr
                   | static_expr IS_GREATER static_expr
                   | static_expr IS_GREATER_OR_EQUAL static_expr'''
    if len(p) == 2:
        # just the scalar
        p[0] = p[1]
    else:
        p[0] = ast.BinaryOp(p[2].lower(), p[1], p[3], lineno=p.lineno(2))

def p_static_expr_group(p):
    'static_expr : LPAREN static_expr RPAREN'
    p[0] = p[2]

def p_static_expr_group_expr(p):
    # Fix 157a2 (CVE-2026-124444): paren groups in static (const/prop/
    # enum-case/declare/param-default) initializers whose inner tokens
    # reduce to `expr`.  Fix 157a's `variable_class_name : LPAREN expr
    # RPAREN` arm pulls `expr : . ...` into every static-initializer
    # closure (via static_scalar → class_constant → variable_class_name),
    # so the inner `60*60*13` of `const T = (60*60*13) + 150` reduces via
    # `expr : scalar` (rule order beats `static_scalar : common_scalar`)
    # and the group lands in the `LPAREN expr RPAREN .` state — which
    # before this fix contained ONLY the variable_class_name item, whose
    # single-reduce state PLY turns into a DEFAULT reduction firing on
    # every lookahead: `+`/`;`/`,` died as "variable_class_name" in a
    # position no production accepts (SyntaxError; the Fix 108
    # static-expression regression family + azuracast/codeigniter corpus
    # files).  With this arm the state carries both complete items and
    # partitions by lookahead exactly like state 345 does for the dynamic
    # context: `::` → variable_class_name (Fix 157a), every static
    # follower (SEMI/COMMA/binop/QUESTION/...) → static_expr.  The two
    # lookahead sets are disjoint — nothing puts `::` after static_expr.
    'static_expr : LPAREN expr RPAREN'
    p[0] = p[2]

def p_static_expr_new(p):
    # Fix 122 (lphply series, CVE-2026-69137 SuiteCRM 7.15.1 CalendarSync
    # corpus): PHP 8.1 "new in initializers" — `new` in parameter/property/
    # const/enum-case defaults, e.g. promoted ctor defaults
    # `protected readonly Foo $x = new Foo()`.
    '''static_expr : NEW class_name_reference ctor_arguments'''
    p[0] = ast.New(p[2], p[3], lineno=p.lineno(1))

def p_static_expr_ternary(p):
    # Fix 56 (corpus gate, codeigniter4): constant expressions with
    # ternaries in property/const defaults —
    # `public $threshold = (ENVIRONMENT === 'production') ? 4 : 9;`
    '''static_expr : static_expr QUESTION static_expr COLON static_expr %prec QUESTION
                   | static_expr QUESTION COLON static_expr %prec QUESTION'''
    if len(p) == 6:
        p[0] = ast.TernaryOp(p[1], p[3], p[5], lineno=p.lineno(2))
    else:
        p[0] = ast.TernaryOp(p[1], p[1], p[4], lineno=p.lineno(2))

def p_static_expr_unary(p):
    '''static_expr : NOT static_expr
                   | PLUS static_expr
                   | MINUS static_expr'''
    # PHP allows unary ~ / + / - in constant expressions (`const C =
    # E_ALL & ~E_DEPRECATED` in the CVE-2026-121429 AzuraCast corpus).
    p[0] = ast.UnaryOp(p[1], p[2], lineno=p.lineno(1))

# Soft-reserved words that remain legal as namespace segments / class names
# (PHP only hard-reserves class names list, not enum/trait/etc. in namespaces).
# Fix 161 (CVE-2026-126431 OpenEMR corpus): INTERFACE joins the list —
# `use OpenEMR\ClinicalDecisionRules\Interface\ControllerRouter;`
# (interface/reports/cdr_log.php:19) is valid PHP 7+ (context-sensitive lexer)
# and the whole file was dropped from the graph on the keyword.
SOFT_RESERVED_IN_NAMES = ('ENUM', 'TRAIT', 'MATCH', 'MIXED', 'READONLY', 'NEVER', 'LIST', 'ARRAY',
                          'INTERFACE')

def p_namespace_name(p):
    '''namespace_name : namespace_name NS_SEPARATOR STRING
                      | namespace_name NS_SEPARATOR soft_reserved_name
                      | STRING
                      | soft_reserved_name'''
    if len(p) == 4:
        p[0] = p[1] + p[2] + p[3]
    else:
        p[0] = p[1]


def p_soft_reserved_name(p):
    '''soft_reserved_name : ENUM
                          | TRAIT
                          | MATCH
                          | MIXED
                          | READONLY
                          | NEVER
                          | LIST
                          | ARRAY
                          | INTERFACE'''
    p[0] = p[1]

def p_encaps_list(p):
    '''encaps_list : encaps_list encaps_var
                   | empty'''
    if len(p) == 3:
        if p[1] == '':
            p[0] = p[2]
        else:
            p[0] = ast.BinaryOp('.', p[1], p[2], lineno=p.lineno(2))
    else:
        p[0] = ''

def p_encaps_list_string(p):
    'encaps_list : encaps_list ENCAPSED_AND_WHITESPACE'
    p2 = process_php_string_escapes(p[2])
    if p[1] == '':
        p[0] = process_php_string_escapes(p[2])
    else:
        if isinstance(p[1], string_type):
            # if it's only a string so far, just append the contents
            p[0] = p[1] + process_php_string_escapes(p[2])
        elif isinstance(p[1], ast.BinaryOp) and isinstance(p[1].right, string_type):
            # if the last right leaf is a string, extend previous binop
            p[0] = ast.BinaryOp('.', p[1].left, p[1].right + process_php_string_escapes(p[2]),
                                lineno=p[1].lineno)
        else:
            # worst case - insert a binaryop
            p[0] = ast.BinaryOp('.', p[1], process_php_string_escapes(p[2]),
                                lineno=p.lineno(2))

def p_encaps_var(p):
    'encaps_var : VARIABLE'
    p[0] = ast.Variable(p[1], lineno=p.lineno(1))

def p_encaps_var_array_offset(p):
    'encaps_var : VARIABLE LBRACKET encaps_var_offset RBRACKET'
    p[0] = ast.ArrayOffset(ast.Variable(p[1], lineno=p.lineno(1)), p[3],
                           lineno=p.lineno(2))

def p_encaps_var_object_property(p):
    'encaps_var : VARIABLE OBJECT_OPERATOR STRING'
    p[0] = ast.ObjectProperty(ast.Variable(p[1], lineno=p.lineno(1)), p[3],
                              lineno=p.lineno(2))

def p_encaps_var_dollar_curly_expr(p):
    'encaps_var : DOLLAR_OPEN_CURLY_BRACES expr RBRACE'
    p[0] = p[2]

def p_encaps_var_dollar_curly_array_offset(p):
    'encaps_var : DOLLAR_OPEN_CURLY_BRACES STRING_VARNAME LBRACKET expr RBRACKET RBRACE'
    p[0] = ast.ArrayOffset(ast.Variable('$' + p[2], lineno=p.lineno(2)), p[4],
                           lineno=p.lineno(3))

def p_encaps_var_curly_variable(p):
    'encaps_var : CURLY_OPEN variable RBRACE'
    p[0] = p[2]

def p_encaps_var_offset_string(p):
    'encaps_var_offset : STRING'
    p[0] = p[1]

def p_encaps_var_offset_num_string(p):
    'encaps_var_offset : NUM_STRING'
    p[0] = int(p[1])

def p_encaps_var_offset_variable(p):
    'encaps_var_offset : VARIABLE'
    p[0] = ast.Variable(p[1], lineno=p.lineno(1))

def p_empty(p):
    'empty : '
    pass

# Error rule for syntax errors
def p_error(t):
    if t:
        raise SyntaxError('invalid syntax', (None, t.lineno, None, t.value))
    else:
        raise SyntaxError('unexpected EOF while parsing', (None, None, None, None))

# Build the grammar
def make_parser(debug=False):
    return yacc.yacc(debug=debug)

def main():
    import argparse
    import os
    ap = argparse.ArgumentParser(description="Parser test tool")
    ap.add_argument('-g', '--generate', dest='generate', action='store_true')
    ap.add_argument('-r', '--recursive', dest='recursive', action='store_true')
    ap.add_argument('-q', '--quiet', dest='quiet', action='store_true')
    ap.add_argument('-d', '--debug', dest='debug', action='store_true')
    ap.add_argument('path', metavar='PATH', nargs='?', type=str)
    args = ap.parse_args()

    if args.generate:
        make_parser(args.debug)
        return

    parser = make_parser(args.debug)
    if args.path is None:
        run_parser(parser, sys.stdin, args.quiet, args.debug)
    elif os.path.isfile(args.path):
        with open(args.path, 'r') as f:
            run_parser(parser, f, args.quiet, args.debug)
    elif os.path.isdir(args.path):
        if not args.recursive:
            print('directory path given, use -r for recursive processing')
        else:
            for root, dirs, files in os.walk(args.path):
                for fpath in files:
                    if not fpath.endswith('.php'):
                        continue
                    with open(os.path.join(root, fpath), 'r') as f:
                        run_parser(parser, f, args.quiet, args.debug)

def run_parser(parser, source, quiet, debug):
    s = source.read()
    lexer = phplex.lexer
    lexer.lineno = 1

    try:
        result = parser.parse(s, lexer=lexer.clone(), debug=debug)
    except SyntaxError as e:
        if e.lineno is not None:
            print(source.name, e, 'near', repr(e.text))
        else:
            print(source.name, e)
        sys.exit(1)
    except:
        print("Critical error in:", source.name)
        raise

    if not quiet:
        import pprint
        for item in result:
            if hasattr(item, 'generic'):
                item = item.generic()
            pprint.pprint(item)

    parser.restart()
