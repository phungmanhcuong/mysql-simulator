"""sqlglot's MySQL dialect with what the simulator needs kept: an empty JSON path, and `||` under PIPES_AS_CONCAT."""
from sqlglot import exp
from sqlglot.dialects.mysql import MySQL
from sqlglot.tokens import TokenType


class SimMySQL(MySQL):
    def to_json_path(self, path):
        if isinstance(path, exp.Literal) and path.is_string and path.name == "":
            return path                                     # sqlglot reads '' as '$'; MySQL refuses it (3143)
        return super().to_json_path(path)


class SimMySQLPipes(SimMySQL):
    DPIPE_IS_STRING_CONCAT = True

    class Parser(MySQL.Parser):
        DISJUNCTION = {k: v for k, v in MySQL.Parser.DISJUNCTION.items() if k != TokenType.DPIPE}

        def _parse_unary(self):                             # || binds tighter than * and ^ here
            this = super()._parse_unary()
            while this is not None and self._match(TokenType.DPIPE):
                this = self.expression(exp.DPipe(this=this, expression=super()._parse_unary()))
            return this


def reader(sql_mode) -> type:
    """The dialect to read a statement with under this sql_mode (ANSI includes PIPES_AS_CONCAT)."""
    modes = str(sql_mode or "").upper().split(",")
    return SimMySQLPipes if {"PIPES_AS_CONCAT", "ANSI"} & {m.strip() for m in modes} else SimMySQL


def joined(tree):
    """`a || b` as CONCAT(a, b), which writes numbers and NULL the MySQL way."""
    for node in list(tree.find_all(exp.DPipe)) if tree is not None else []:
        made = exp.Concat(expressions=[node.this, node.expression])
        if node is tree:
            return made
        node.replace(made)
    return tree
