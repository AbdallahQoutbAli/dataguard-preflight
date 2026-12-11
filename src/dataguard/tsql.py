"""Parse the deliberately small subset used by the preflight policy."""

import re
from dataclasses import dataclass

MAX_SQL_CHARS = 16_384

TOKEN = re.compile(
    r"(?P<space>[ \t\r\n]+)|(?P<line_comment>--[^\r\n]*)|"
    r"(?P<quoted>\[(?:[^\]\x00-\x1f]|\]\])+\])|"
    r"(?P<word>[A-Za-z_][A-Za-z_0-9]*)|(?P<number>[0-9]{1,5})|"
    r"(?P<punct>[.;(),])"
)

SIMPLE_TYPES = {
    "bigint", "bit", "date", "datetime", "float", "int", "money", "real",
    "smalldatetime", "smallint", "smallmoney", "tinyint", "uniqueidentifier",
}
LENGTH_TYPES = {
    "binary": 8000, "char": 8000, "nchar": 4000, "nvarchar": 4000,
    "varbinary": 8000, "varchar": 8000,
}
SCALE_TYPES = {"datetime2", "datetimeoffset", "time"}
RESERVED = {
    "add", "alter", "and", "as", "by", "case", "check", "column", "constraint",
    "create", "default", "delete", "drop", "exec", "foreign", "from", "go",
    "group", "identity", "index", "insert", "into", "key", "not", "null",
    "on", "order", "primary", "references", "select", "set", "table", "unique",
    "update", "use", "view", "where", "with",
}


class UnsupportedSQL(ValueError):
    """The statement falls outside the supported syntax."""


@dataclass(frozen=True)
class Change:
    operation: str
    schema: str
    table: str
    column: str
    data_type: str | None = None
    nullable: bool | None = None


def tokenize(sql: str) -> list[tuple[str, str]]:
    if len(sql) > MAX_SQL_CHARS:
        raise UnsupportedSQL("SQL exceeds the size limit")
    tokens = []
    offset = 0
    while offset < len(sql):
        if sql.startswith("/*", offset):
            end = sql.find("*/", offset + 2)
            if end < 0 or "/*" in sql[offset + 2:end]:
                raise UnsupportedSQL("Unclosed or nested block comment")
            offset = end + 2
            continue
        match = TOKEN.match(sql, offset)
        if match is None:
            raise UnsupportedSQL("Unsupported character or SQL construct")
        if match.lastgroup not in {"space", "line_comment"}:
            tokens.append((match.lastgroup, match.group()))
        offset = match.end()
    return tokens


class Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = iter(tokens)
        self.current = next(self.tokens, ("end", ""))

    def take(self) -> tuple[str, str]:
        token = self.current
        self.current = next(self.tokens, ("end", ""))
        return token

    def accept(self, value: str) -> bool:
        kind, current = self.current
        if kind in {"word", "punct"} and current.lower() == value.lower():
            self.take()
            return True
        return False

    def require(self, value: str) -> None:
        if not self.accept(value):
            raise UnsupportedSQL(f"Expected {value}")

    def identifier(self) -> str:
        kind, value = self.take()
        if kind == "quoted":
            value = value[1:-1].replace("]]", "]")
        elif kind != "word" or value.lower() in RESERVED:
            raise UnsupportedSQL("Expected a regular or bracket-quoted identifier")
        if not value.strip() or len(value.encode("utf-16-le", errors="surrogatepass")) > 256:
            raise UnsupportedSQL("Invalid identifier")
        return value

    def number(self) -> int:
        kind, value = self.take()
        if kind != "number":
            raise UnsupportedSQL("Expected a type parameter")
        return int(value)

    def data_type(self) -> str:
        kind, name = self.take()
        name = name.lower()
        if kind != "word":
            raise UnsupportedSQL("Expected a supported built-in data type")
        if name in SIMPLE_TYPES:
            return name
        if name in LENGTH_TYPES:
            self.require("(")
            if name in {"nvarchar", "varchar", "varbinary"} and self.accept("max"):
                length = "max"
            else:
                size = self.number()
                if not 1 <= size <= LENGTH_TYPES[name]:
                    raise UnsupportedSQL("Invalid type length")
                length = str(size)
            self.require(")")
            return f"{name}({length})"
        if name in {"decimal", "numeric"}:
            self.require("(")
            precision = self.number()
            scale = self.number() if self.accept(",") else 0
            self.require(")")
            if not 1 <= precision <= 38 or not 0 <= scale <= precision:
                raise UnsupportedSQL("Invalid precision or scale")
            return f"{name}({precision},{scale})"
        if name in SCALE_TYPES:
            if not self.accept("("):
                return name
            scale = self.number()
            self.require(")")
            if not 0 <= scale <= 7:
                raise UnsupportedSQL("Invalid fractional seconds precision")
            return f"{name}({scale})"
        raise UnsupportedSQL("Unsupported data type")


def parse_change(sql: str) -> Change:
    parser = Parser(tokenize(sql))
    parser.require("ALTER")
    parser.require("TABLE")
    schema = parser.identifier()
    parser.require(".")
    table = parser.identifier()

    if parser.accept("ADD"):
        operation = "add"
    elif parser.accept("DROP"):
        parser.require("COLUMN")
        operation = "drop"
    elif parser.accept("ALTER"):
        parser.require("COLUMN")
        operation = "alter"
    else:
        raise UnsupportedSQL("Expected ADD, DROP COLUMN or ALTER COLUMN")

    column = parser.identifier()
    data_type = None
    nullable = None
    if operation != "drop":
        data_type = parser.data_type()
        if parser.accept("NOT"):
            parser.require("NULL")
            nullable = False
        elif parser.accept("NULL"):
            nullable = True
    parser.accept(";")
    if parser.current[0] != "end":
        raise UnsupportedSQL("Only one supported change with no trailing clauses is accepted")
    return Change(operation, schema, table, column, data_type, nullable)
