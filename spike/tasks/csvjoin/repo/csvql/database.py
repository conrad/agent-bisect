from .executor import Result, execute
from .parser import parse
from .table import Table, load_table
from .types import ColType


class Database:
    def __init__(self) -> None:
        self.tables: dict[str, Table] = {}

    def load_csv(self, name: str, text: str) -> None:
        """Load CSV text as table `name`, replacing any table with that name."""
        self.tables[name] = load_table(name, text)

    def column_types(self, name: str) -> dict[str, ColType]:
        t = self.tables[name]
        return dict(zip(t.columns, t.types))

    def query(self, sql: str) -> Result:
        return execute(parse(sql), self.tables)
