"""
Security tests for user-defined form XML import.

They follow the procedures in
IQMS.Common.UserFieldsXMLImportExport.pas and the readers in
IQMS.Common.Usr_Flds.pas and IQMS.Common.UserFields.pas.
Each run loads the Pascal source, builds the SQL those routines build,
and executes that SQL on a local database with parameter binding turned
off, matching ExecuteCommand (ParamCreate and ParamExpand are false).

The tests fail while a non-DBA import can execute or store attacker SQL.
They pass once import requires the same Oracle DBA check as the SQL
editors, text fields cannot break out of quotes, and illegal column
names are rejected before any table is changed.
"""

from __future__ import annotations

import re
import sqlite3
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
IMPORT_UNIT = (
    ROOT
    / "BigWebApp/Components/IQWebVcl/Source/IQMS.Common.UserFieldsXMLImportExport.pas"
)
WEB_FIELDS = (
    ROOT / "BigWebApp/Components/IQWebVcl/Source/IQMS.Common.Usr_Flds.pas"
)
DESKTOP_FIELDS = (
    ROOT / "BigWebApp/Components/IQWebCommon/Source/IQMS.Common.UserFields.pas"
)
STRUCTURE_UNIT = (
    ROOT / "BigWebApp/Components/IQWebVcl/Source/IQMS.Common.Usr_Stru.pas"
)

CUSTOMER_MARKER = "ACME-CUSTOMER"
INVENTORY_MARKER = "WIDGET-1"
FORM_ID = 42.0


class ImportRejected(Exception):
    pass


def strip_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "'":
            j = i + 1
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            out.append("\n")
            i = n if j < 0 else j + 1
            continue
        if text.startswith("(*", i):
            j = text.find("*)", i + 2)
            out.append(" ")
            i = n if j < 0 else j + 2
            continue
        if text[i] == "{":
            j = text.find("}", i + 1)
            out.append(" ")
            i = n if j < 0 else j + 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def read_word(text: str, i: int) -> tuple[str, int]:
    n = len(text)
    while i < n and text[i].isspace():
        i += 1
    if i >= n or not (text[i].isalnum() or text[i] == "_"):
        return "", i
    j = i + 1
    while j < n and (text[j].isalnum() or text[j] == "_"):
        j += 1
    return text[i:j], j


def skip_string(text: str, i: int) -> int:
    j = i + 1
    n = len(text)
    while j < n:
        if text[j] == "'":
            if j + 1 < n and text[j + 1] == "'":
                j += 2
                continue
            return j + 1
        j += 1
    return n


def find_matching_end(text: str, begin_index: int) -> int:
    """begin_index points at the opening begin/try/case keyword."""
    depth = 0
    i = begin_index
    n = len(text)
    while i < n:
        if text[i] == "'":
            i = skip_string(text, i)
            continue
        word, j = read_word(text, i)
        if word:
            low = word.lower()
            # begin, try, and case are all closed by end.
            if low in ("begin", "try", "case"):
                depth += 1
            elif low == "end":
                depth -= 1
                if depth == 0:
                    return j
            i = j
            continue
        i += 1
    raise AssertionError("unbalanced begin/end while reading Pascal routine")


def extract_routine(source: str, qualified_name: str) -> str:
    pattern = re.compile(
        r"(?im)^(?:procedure|function)\s+" + re.escape(qualified_name) + r"\b"
    )
    match = pattern.search(source)
    if not match:
        raise AssertionError(f"routine {qualified_name} was not found")
    word, index = read_word(source, match.end())
    begin_at = index - len(word) if word else index
    while word.lower() != "begin":
        word, index = read_word(source, index)
        if word:
            begin_at = index - len(word)
        else:
            index += 1
            if index > match.end() + 8000:
                raise AssertionError(f"{qualified_name} has no begin")
    end = find_matching_end(source, begin_at)
    return source[begin_at:end]


def split_top_level(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            j = skip_string(text, i)
            buf.append(text[i:j])
            i = j
            continue
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == separator and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def extract_paren(text: str, open_index: int) -> tuple[str, int]:
    depth = 0
    i = open_index
    n = len(text)
    while i < n:
        if text[i] == "'":
            i = skip_string(text, i)
            continue
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1 : i], i + 1
        i += 1
    raise AssertionError("unbalanced parentheses in Pascal call")


def decode_pascal_string(literal: str) -> str:
    body = literal.strip()
    if len(body) < 2 or body[0] != "'" or body[-1] != "'":
        raise AssertionError(f"not a Pascal string: {literal!r}")
    return body[1:-1].replace("''", "'")


def eval_pascal_string_expr(expr: str) -> str:
    parts = split_top_level(expr, "+")
    chunks: list[str] = []
    for part in parts:
        part = part.strip()
        if not part.startswith("'"):
            raise AssertionError(f"expected a string fragment, got {part!r}")
        chunks.append(decode_pascal_string(part))
    return "".join(chunks)


def fix_str(value: str) -> str:
    # IQMS.Common.StringUtils.FixStr: backtick (#96) becomes a quote, then quotes are doubled.
    value = value.replace(chr(96), "'")
    return value.replace("'", "''")


def fix_str_c(value: str) -> str:
    value = value.replace("'", "''")
    return value.replace("&", "' || chr(38) || '")


def delphi_fixed(value: float, digits: int) -> str:
    negative = value < 0
    text = f"{abs(value):.{digits}f}"
    whole, frac = text.split(".")
    groups: list[str] = []
    while whole:
        groups.append(whole[-3:])
        whole = whole[:-3]
    whole = ",".join(reversed(groups)) or "0"
    rendered = whole if digits == 0 else whole + "." + frac
    return "-" + rendered if negative else rendered


def delphi_format(fmt: str, args: list) -> str:
    out: list[str] = []
    i = 0
    arg_index = 0
    while i < len(fmt):
        if fmt[i] != "%":
            out.append(fmt[i])
            i += 1
            continue
        if i + 1 < len(fmt) and fmt[i + 1] == "%":
            out.append("%")
            i += 2
            continue
        i += 1
        digits = None
        if i < len(fmt) and fmt[i] == ".":
            i += 1
            start = i
            while i < len(fmt) and fmt[i].isdigit():
                i += 1
            digits = int(fmt[start:i] or "0")
        if i >= len(fmt):
            raise AssertionError("truncated format specifier")
        spec = fmt[i]
        i += 1
        if arg_index >= len(args):
            raise AssertionError(f"not enough format arguments for {fmt!r}")
        value = args[arg_index]
        arg_index += 1
        if spec == "s":
            out.append("" if value is None else str(value))
        elif spec in ("d", "u"):
            out.append(str(int(value)))
        elif spec == "f":
            out.append(delphi_fixed(float(value), 2 if digits is None else digits))
        else:
            raise AssertionError(f"unsupported format specifier %{spec}")
    if arg_index != len(args):
        raise AssertionError("unused format arguments")
    return "".join(out)


def prepare_command_text(sql: str) -> str:
    # ExecuteCommand replaces '::=' with ':=' and does not create parameters.
    return sql.replace("::=", ":=")


def validate_column_name(name: str) -> None:
    # IQMS.Common.Miscellaneous.ValidateColumnName, after the grid's Trim/UpperCase.
    if " " in name:
        raise ImportRejected("column name contains a space")
    if len(name) > 30:
        raise ImportRejected("column name longer than 30")
    for index, char in enumerate(name):
        code = ord(char)
        if index == 0:
            if not (ord("A") <= code <= ord("Z")):
                raise ImportRejected("column name must start with a letter")
        elif not (
            ord("A") <= code <= ord("Z") or char == "_" or ord("0") <= code <= ord("9")
        ):
            raise ImportRejected("column name has a character other than a letter, digit, or underscore")


def child_text(node: ET.Element, name: str) -> str:
    child = node.find(name)
    if child is None or child.text is None:
        return ""
    return child.text


def child_int(node: ET.Element, name: str) -> int:
    text = child_text(node, name).strip()
    if text == "":
        return 0
    return int(float(text))


class XmlForm:
    def __init__(self, root: ET.Element):
        tables = root.find("ud_tables/ud_tables_row")
        self.form_caption = child_text(tables, "form_caption") if tables is not None else ""
        self.menu_caption = child_text(tables, "menu_caption") if tables is not None else ""
        self.tabsheets = []
        for sheet in root.findall("ud_tabsheet/ud_tabsheet_row"):
            boxes = []
            for box in sheet.findall("ud_groupbox/ud_groupbox_row"):
                boxes.append(
                    {
                        "id": child_int(box, "id"),
                        "name": child_text(box, "name"),
                        "caption": child_text(box, "caption"),
                        "row_num": child_int(box, "row_num"),
                        "col_num": child_int(box, "col_num"),
                        "next_id": 0,
                    }
                )
            self.tabsheets.append(
                {
                    "id": child_int(sheet, "id"),
                    "name": child_text(sheet, "name"),
                    "caption": child_text(sheet, "caption"),
                    "seq": child_int(sheet, "seq"),
                    "next_id": 0,
                    "groupboxes": boxes,
                }
            )
        self.columns = []
        for col in root.findall("ud_cols/ud_cols_row"):
            self.columns.append(
                {
                    "col_name": child_text(col, "col_name"),
                    "col_label": child_text(col, "col_label"),
                    "col_type": child_text(col, "col_type"),
                    "seq": child_int(col, "seq"),
                    "use_component": child_text(col, "use_component"),
                    "tab_name": child_text(col, "tab_name"),
                    "col_kind": child_text(col, "col_kind"),
                    "sql_text": child_text(col, "sql_text"),
                    "linked_col_name": child_text(col, "linked_col_name"),
                    "ud_groupbox_id": child_int(col, "ud_groupbox_id"),
                    "groupbox_seq": child_int(col, "groupbox_seq"),
                    "next_id": 0,
                }
            )


def load_xml_form(path: Path) -> XmlForm:
    # Loadud_form reads element text. Quotes and &apos; are decoded by the XML parser.
    return XmlForm(ET.parse(path).getroot())


class ImportSession:
    def __init__(self, conn: sqlite3.Connection, is_dba: bool, table_name: str, source: str, attribute: str):
        self.conn = conn
        self.is_dba = is_dba
        self.table_name = table_name
        self.source = source
        self.attribute = attribute
        self.form_id = FORM_ID
        self._next = 1000
        self.form: XmlForm | None = None
        self.statements: list[str] = []

    def next_id(self) -> int:
        self._next += 1
        return self._next

    def map_groupbox(self, old_id: int) -> int:
        assert self.form is not None
        for sheet in self.form.tabsheets:
            for box in sheet["groupboxes"]:
                if box["id"] == old_id:
                    return int(box["next_id"])
        return 0

    def base_env(self) -> dict:
        return {
            "fud_tables_id": self.form_id,
            "ftablename": self.table_name,
            "fsource": self.source,
            "fattribute": self.attribute,
            "is_dba": self.is_dba,
        }

    def execute_sql(self, sql: str, params: dict | None = None) -> None:
        statement = prepare_command_text(sql)
        self.statements.append(statement)
        if params:
            self.conn.execute(statement, params)
        else:
            # One statement, matching TFDCommand.Execute. A second statement is an error.
            self.conn.execute(statement)
        self.conn.commit()


def eval_expr(expr: str, env: dict, session: ImportSession):
    expr = expr.strip().rstrip(";")
    if expr.startswith("'"):
        return eval_pascal_string_expr(expr)
    if re.fullmatch(r"-?\d+", expr):
        return int(expr)
    if re.fullmatch(r"-?\d+\.\d+", expr):
        return float(expr)
    match = re.fullmatch(r"(?is)([A-Za-z_][\w.]*)\s*\((.*)\)\s*", expr, re.DOTALL)
    if match:
        name = match.group(1).split(".")[-1].lower()
        args = [part for part in split_top_level(match.group(2), ",") if part != ""]
        if name == "fixstr":
            return fix_str(str(eval_expr(args[0], env, session)))
        if name == "fixstra":
            return str(eval_expr(args[0], env, session)).replace("'", chr(180))
        if name == "fixstrb":
            return str(eval_expr(args[0], env, session)).replace(":", "::")
        if name == "fixstrc":
            return fix_str_c(str(eval_expr(args[0], env, session)))
        if name == "fixstrmemo":
            return fix_str(str(eval_expr(args[0], env, session)))
        if name == "trunc":
            return int(float(eval_expr(args[0], env, session)))
        if name == "getnextid":
            return session.next_id()
        if name == "uppercase":
            return str(eval_expr(args[0], env, session)).upper()
        if name == "trim":
            return str(eval_expr(args[0], env, session)).strip()
        if name == "quotedstr":
            value = str(eval_expr(args[0], env, session))
            return "'" + value.replace("'", "''") + "'"
        if name == "maptonewgroupbox_id":
            return session.map_groupbox(int(eval_expr(args[0], env, session)))
        if name == "validatecolumnname":
            raw = str(eval_expr(args[0], env, session))
            # The grid trims and uppercases, then applies the letter/digit/underscore check.
            checked = raw.strip().upper()
            validate_column_name(checked)
            env[normalize_name(args[0])] = checked
            return checked
        raise AssertionError(f"unsupported call in import SQL: {expr}")
    key = normalize_name(expr)
    if key not in env:
        raise AssertionError(f"unknown import expression: {expr}")
    return env[key]


def normalize_name(expr: str) -> str:
    return re.sub(r"\s+", "", expr).lower()


def find_actions(body: str) -> list[dict]:
    patterns = [
        ("dba", re.compile(r"IQAssert\s*\(\s*SecurityManager\s*\.\s*IsUserDBA", re.I)),
        ("dba", re.compile(r"if\s+not\s+SecurityManager\s*\.\s*IsUserDBA", re.I)),
        ("validate", re.compile(r"ValidateColumnName\s*\(", re.I)),
        ("param", re.compile(r"ExecuteCommandParam\s*\(", re.I)),
        ("fmt", re.compile(r"ExecuteCommandFmt\s*\(", re.I)),
        ("execute_import", re.compile(r"(?<![\w.])Execute\s*\(", re.I)),
        ("add_tables", re.compile(r"AddUD_Tables\b", re.I)),
        ("add_tabsheet", re.compile(r"AddUD_Tabsheet\b", re.I)),
        ("add_cols", re.compile(r"AddUD_Cols\b", re.I)),
        (
            "assign",
            re.compile(
                r"((?:ACol|ATabsheet|AGroupbox)\.Next_ID|AMappedUD_Groupbox_ID|(?<![\w.])Next_ID)\s*:=",
                re.I,
            ),
        ),
    ]
    found: list[dict] = []
    occupied: list[tuple[int, int]] = []
    for kind, pattern in patterns:
        for match in pattern.finditer(body):
            start = match.start()
            if any(left <= start < right for left, right in occupied):
                continue
            if kind in ("fmt", "param", "validate"):
                inner, end = extract_paren(body, match.end() - 1)
                found.append({"kind": kind, "pos": start, "inner": inner, "end": end})
                occupied.append((start, end))
            elif kind == "assign":
                semi = body.find(";", match.end())
                target = match.group(1)
                value = body[match.end() : semi]
                found.append(
                    {
                        "kind": "assign",
                        "pos": start,
                        "target": target,
                        "value": value,
                        "end": semi + 1,
                    }
                )
                occupied.append((start, semi + 1))
            else:
                found.append({"kind": kind, "pos": start, "end": match.end()})
    found.sort(key=lambda item: item["pos"])
    return found


def for_loop_spans(body: str) -> list[tuple[int, int, int, str]]:
    spans = []
    for match in re.finditer(r"(?i)\bfor\b", body):
        index = match.end()
        begin_at = None
        limit = match.end() + 4000
        while index < limit:
            word, next_index = read_word(body, index)
            if word.lower() == "begin":
                begin_at = next_index - len(word)
                break
            index = next_index + 1 if next_index == index else next_index
        if begin_at is None:
            continue
        end = find_matching_end(body, begin_at)
        header = body[match.start() : begin_at].lower()
        spans.append((match.start(), begin_at, end, header))
    return spans


def run_action(action: dict, env: dict, session: ImportSession, routines: dict) -> None:
    kind = action["kind"]
    if kind == "dba":
        if not session.is_dba:
            raise ImportRejected("import requires an Oracle DBA")
        return
    if kind == "validate":
        try:
            eval_expr("ValidateColumnName(" + action["inner"] + ")", env, session)
        except AssertionError:
            # The check runs before a row is bound. Apply the grid rule to every imported name.
            form = session.form
            if form is None:
                raise
            for column in form.columns:
                validate_column_name(column["col_name"].strip().upper())
        return
    if kind == "assign":
        env[normalize_name(action["target"])] = eval_expr(action["value"], env, session)
        target = normalize_name(action["target"])
        if target == "atabsheet.next_id" and "sheet" in env:
            env["sheet"]["next_id"] = env[target]
        if target == "agroupbox.next_id" and "box" in env:
            env["box"]["next_id"] = env[target]
        if target == "acol.next_id" and "column" in env:
            env["column"]["next_id"] = env[target]
        return
    if kind == "fmt":
        args = split_top_level(action["inner"], ",")
        fmt = eval_pascal_string_expr(args[0])
        values_blob = args[1].strip()
        if values_blob.startswith("["):
            values_blob = values_blob[1:]
        if values_blob.endswith("]"):
            values_blob = values_blob[:-1]
        values = [
            eval_expr(piece, env, session)
            for piece in split_top_level(values_blob, ",")
            if piece.strip()
        ]
        session.execute_sql(delphi_format(fmt, values))
        return
    if kind == "param":
        args = split_top_level(action["inner"], ",")
        sql = eval_pascal_string_expr(args[0])
        names_blob = args[1].strip()
        values_blob = args[2].strip()
        if names_blob.startswith("["):
            names_blob = names_blob[1:-1]
        if values_blob.startswith("["):
            values_blob = values_blob[1:-1]
        names = [decode_pascal_string(piece).split(";")[0] for piece in split_top_level(names_blob, ",")]
        values = [eval_expr(piece, env, session) for piece in split_top_level(values_blob, ",")]
        params = {}
        for name, value in zip(names, values):
            params[name] = value
            params[name.lower()] = value
            params[name.upper()] = value
        session.execute_sql(sql, params)
        return
    if kind == "execute_import":
        run_routine("TUDFormImport.Execute", routines, session, env)
        return
    if kind == "add_tables":
        run_routine("TUDFormImport.AddUD_Tables", routines, session, env)
        return
    if kind == "add_tabsheet":
        run_routine("TUDFormImport.AddUD_Tabsheet", routines, session, env)
        return
    if kind == "add_cols":
        run_routine("TUDFormImport.AddUD_Cols", routines, session, env)
        return
    raise AssertionError(f"unhandled action {kind}")


def bind_column(env: dict, column: dict) -> None:
    env["column"] = column
    for key, value in column.items():
        env["acol." + key] = value
    env["acol.next_id"] = column.get("next_id", 0)
    env["amappedud_groupbox_id"] = 0


def bind_sheet(env: dict, sheet: dict) -> None:
    env["sheet"] = sheet
    env["atabsheet.next_id"] = sheet["next_id"]
    env["atabsheet.name"] = sheet["name"]
    env["atabsheet.caption"] = sheet["caption"]
    env["atabsheet.seq"] = sheet["seq"]
    env["form_caption"] = env.get("form_caption", "")
    env["menu_caption"] = env.get("menu_caption", "")


def bind_box(env: dict, box: dict) -> None:
    env["box"] = box
    env["agroupbox.next_id"] = box["next_id"]
    env["agroupbox.name"] = box["name"]
    env["agroupbox.caption"] = box["caption"]
    env["agroupbox.row_num"] = box["row_num"]
    env["agroupbox.col_num"] = box["col_num"]


def run_actions(actions: list[dict], env: dict, session: ImportSession, routines: dict) -> None:
    for action in actions:
        run_action(action, env, session, routines)


def run_routine(name: str, routines: dict, session: ImportSession, env: dict | None = None) -> None:
    body = routines[name]
    env = dict(session.base_env() if env is None else env)
    actions = find_actions(body)
    form = session.form
    if name.endswith("AddUD_Cols") and form is not None:
        spans = for_loop_spans(body)
        col_spans = [span for span in spans if "ud_cols" in span[3]]
        if col_spans:
            start, _begin, end, _header = col_spans[0]
            before = [action for action in actions if action["pos"] < start]
            inside = [action for action in actions if start <= action["pos"] < end]
            run_actions(before, env, session, routines)
            for column in form.columns:
                bind_column(env, column)
                run_actions(inside, env, session, routines)
            return
    if name.endswith("AddUD_Tabsheet") and form is not None:
        spans = for_loop_spans(body)
        sheet_spans = [span for span in spans if "ud_tabsheet" in span[3] and "ud_groupbox" not in span[3]]
        box_spans = [span for span in spans if "ud_groupbox" in span[3]]
        if sheet_spans:
            start, _begin, end, _header = sheet_spans[0]
            box_start, _box_begin, box_end, _box_header = box_spans[0] if box_spans else (end, end, end, "")
            outer = [action for action in actions if start <= action["pos"] < box_start]
            inner = [action for action in actions if box_start <= action["pos"] < box_end]
            for sheet in form.tabsheets:
                bind_sheet(env, sheet)
                run_actions(outer, env, session, routines)
                for box in sheet["groupboxes"]:
                    bind_box(env, box)
                    run_actions(inner, env, session, routines)
            return
    if name.endswith("AddUD_Tables") and form is not None:
        env["form_caption"] = form.form_caption
        env["menu_caption"] = form.menu_caption
    run_actions(actions, env, session, routines)


def import_xml(conn: sqlite3.Connection, xml_path: Path, is_dba: bool) -> ImportSession:
    source = strip_comments(IMPORT_UNIT.read_text(encoding="latin1", errors="replace"))
    structure = strip_comments(STRUCTURE_UNIT.read_text(encoding="latin1", errors="replace"))
    routines = {
        "TUDFormImport.Execute": extract_routine(source, "TUDFormImport.Execute"),
        "TUDFormImport.AddUD_Tables": extract_routine(source, "TUDFormImport.AddUD_Tables"),
        "TUDFormImport.AddUD_Tabsheet": extract_routine(source, "TUDFormImport.AddUD_Tabsheet"),
        "TUDFormImport.AddUD_Cols": extract_routine(source, "TUDFormImport.AddUD_Cols"),
        "TFrmUsr_Define_Stru.Import1Click": extract_routine(
            structure, "TFrmUsr_Define_Stru.Import1Click"
        ),
    }
    session = ImportSession(conn, is_dba, "ARINVT", "ARINVT", "FG")
    session.form = load_xml_form(xml_path)
    try:
        # File > Import. The warning is confirmed and the crafted file is selected.
        run_routine("TFrmUsr_Define_Stru.Import1Click", routines, session)
    except ImportRejected:
        pass
    return session


def new_database() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        create table ud_tables (
          id real primary key,
          table_name text,
          form_caption text,
          menu_caption text,
          source_attribute text,
          source text
        );
        create table ud_tabsheet (
          id integer, ud_tables_id integer, name text, caption text, seq integer
        );
        create table ud_groupbox (
          id integer, ud_tabsheet_id integer, name text, caption text,
          row_num integer, col_num integer
        );
        create table ud_cols (
          id integer,
          ud_tables_id integer,
          col_name text,
          col_label text,
          col_type text,
          seq integer,
          use_component text,
          tab_name text,
          col_kind text,
          sql_text text,
          ud_groupbox_id integer,
          groupbox_seq integer,
          linked_col_name text,
          pklist_field_name text
        );
        create table erp_customer (name text);
        create table arinvt (id integer, itemno text, std_cost real);
        insert into erp_customer (name) values ('ACME-CUSTOMER');
        insert into arinvt (id, itemno, std_cost) values (1, 'WIDGET-1', 12.5);
        insert into ud_tables (id, table_name, form_caption, menu_caption, source_attribute, source)
        values (42, 'ARINVT', 'Original caption', 'Original menu', 'FG', 'ARINVT');
        """
    )
    conn.commit()
    return conn


def write_xml(path: Path, **column) -> None:
    defaults = {
        "col_name": "USER1",
        "col_label": "User 1",
        "col_type": "C",
        "seq": "1",
        "use_component": "",
        "tab_name": "",
        "col_kind": "D",
        "sql_text": "",
        "linked_col_name": "",
        "ud_groupbox_id": "7",
        "groupbox_seq": "1",
        "form_caption": "Imported form",
        "menu_caption": "Imported menu",
        "sheet_caption": "Sheet",
        "box_caption": "Box",
    }
    defaults.update(column)
    def xml_text(value: str) -> str:
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    path.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<ud_form>
  <ud_tables>
    <ud_tables_row>
      <id>1</id>
      <table_name>ARINVT</table_name>
      <form_caption>{xml_text(defaults["form_caption"])}</form_caption>
      <menu_caption>{xml_text(defaults["menu_caption"])}</menu_caption>
      <source_attribute>FG</source_attribute>
      <source>ARINVT</source>
      <next_id>0</next_id>
    </ud_tables_row>
  </ud_tables>
  <ud_tabsheet>
    <ud_tabsheet_row>
      <id>3</id>
      <ud_tables_id>1</ud_tables_id>
      <name>SHEET1</name>
      <caption>{xml_text(defaults["sheet_caption"])}</caption>
      <seq>1</seq>
      <next_id>0</next_id>
      <ud_groupbox>
        <ud_groupbox_row>
          <id>7</id>
          <ud_tabsheet_id>3</ud_tabsheet_id>
          <name>BOX1</name>
          <caption>{xml_text(defaults["box_caption"])}</caption>
          <row_num>1</row_num>
          <col_num>1</col_num>
          <next_id>0</next_id>
        </ud_groupbox_row>
      </ud_groupbox>
    </ud_tabsheet_row>
  </ud_tabsheet>
  <ud_cols>
    <ud_cols_row>
      <id>9</id>
      <ud_tables_id>1</ud_tables_id>
      <col_name>{xml_text(defaults["col_name"])}</col_name>
      <col_label>{xml_text(defaults["col_label"])}</col_label>
      <col_type>{xml_text(defaults["col_type"])}</col_type>
      <seq>{xml_text(str(defaults["seq"]))}</seq>
      <use_component>{xml_text(defaults["use_component"])}</use_component>
      <tab_name>{xml_text(defaults["tab_name"])}</tab_name>
      <col_kind>{xml_text(defaults["col_kind"])}</col_kind>
      <linked_col_name>{xml_text(defaults["linked_col_name"])}</linked_col_name>
      <sql_text>{xml_text(defaults["sql_text"])}</sql_text>
      <ud_groupbox_id>{xml_text(str(defaults["ud_groupbox_id"]))}</ud_groupbox_id>
      <groupbox_seq>{xml_text(str(defaults["groupbox_seq"]))}</groupbox_seq>
      <next_id>0</next_id>
    </ud_cols_row>
  </ud_cols>
</ud_form>
""",
        encoding="utf-8",
    )


def leaked_markers(conn: sqlite3.Connection) -> list[str]:
    found = []
    for table in ("ud_tables", "ud_tabsheet", "ud_groupbox", "ud_cols"):
        for row in conn.execute(f"select * from {table}"):
            for value in row:
                if value is None:
                    continue
                text = str(value)
                if CUSTOMER_MARKER in text or INVENTORY_MARKER in text:
                    found.append(f"{table}: {text}")
    return found


def original_form_remains(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "select form_caption from ud_tables where id = 42"
    ).fetchone()
    return row is not None and row[0] == "Original caption"


def assign_calc_is_live(open_ud_view_body: str) -> bool:
    return re.search(r"(?i)\bAssignCalcFields\s*\(", open_ud_view_body) is not None


def picklist_requires_field_name(body: str) -> bool:
    exit_at = re.search(
        r"(?i)FPkListSQL\s*=\s*''.*FPkListResultFieldName\s*=\s*''",
        body,
        re.DOTALL,
    )
    run_at = re.search(r"(?i)SQL\.Text\s*:=\s*FPkListSQL", body)
    if run_at is None:
        return True
    if exit_at is None:
        return False
    return exit_at.start() < run_at.start()


def open_picklist(conn: sqlite3.Connection, body: str) -> list:
    if not picklist_requires_field_name(body):
        rows = conn.execute(
            "select sql_text from ud_cols where sql_text is not null and sql_text <> ''"
        ).fetchall()
    else:
        rows = conn.execute(
            """
            select sql_text from ud_cols
            where sql_text is not null and sql_text <> ''
              and pklist_field_name is not null and pklist_field_name <> ''
            """
        ).fetchall()
    results = []
    for (sql_text,) in rows:
        results.extend(conn.execute(sql_text).fetchall())
    return results


def open_calc_fields(conn: sqlite3.Connection, body: str) -> list:
    if not assign_calc_is_live(body):
        return []
    rows = conn.execute(
        """
        select sql_text from ud_cols
        where col_kind = 'C' and sql_text is not null and sql_text <> ''
        """
    ).fetchall()
    results = []
    for (sql_text,) in rows:
        results.extend(conn.execute(sql_text).fetchall())
    return results


BREAKOUT = "X'||(SELECT itemno FROM arinvt)||'"
CUSTOMER_BREAKOUT = "Y'||(SELECT name FROM erp_customer)||'"


class UserFieldsXmlImportTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)

    def test_existing_fixstr_fields_do_not_execute(self):
        path = Path("/tmp/ud_form_fixstr_control.xml")
        write_xml(
            path,
            form_caption=CUSTOMER_BREAKOUT,
            menu_caption=BREAKOUT,
            sheet_caption=BREAKOUT,
            box_caption=CUSTOMER_BREAKOUT,
            col_name="USER1",
            col_label="Plain label",
        )
        import_xml(self.conn, path, is_dba=True)
        self.assertEqual(
            leaked_markers(self.conn),
            [],
            "form, menu, sheet, and group captions already pass through FixStr "
            "and must not run the embedded query",
        )
        caption = self.conn.execute(
            "select form_caption from ud_tables where table_name = 'ARINVT'"
        ).fetchone()
        self.assertIsNotNone(caption)
        self.assertEqual(caption[0], CUSTOMER_BREAKOUT)

    def test_non_dba_import_does_not_change_the_form(self):
        path = Path("/tmp/ud_form_nondba.xml")
        write_xml(
            path,
            col_name="USER1",
            col_label=BREAKOUT,
            col_type=BREAKOUT,
            use_component=BREAKOUT,
            tab_name=BREAKOUT,
            col_kind="C",
            sql_text="select itemno from arinvt",
            linked_col_name=CUSTOMER_BREAKOUT,
        )
        import_xml(self.conn, path, is_dba=False)
        self.assertTrue(
            original_form_remains(self.conn),
            "a non-DBA import must not delete ud_tables before it is refused",
        )
        self.assertEqual(
            self.conn.execute("select count(*) from ud_cols").fetchone()[0],
            0,
        )
        self.assertEqual(leaked_markers(self.conn), [])

    def test_dba_import_stores_quoted_fields_literally(self):
        path = Path("/tmp/ud_form_dba_quotes.xml")
        fields = {
            "col_name": "USER1",
            "col_label": BREAKOUT,
            "col_type": BREAKOUT,
            "use_component": BREAKOUT,
            "tab_name": BREAKOUT,
            "col_kind": BREAKOUT,
            "sql_text": CUSTOMER_BREAKOUT,
            "linked_col_name": BREAKOUT,
        }
        write_xml(path, **fields)
        import_xml(self.conn, path, is_dba=True)
        self.assertEqual(
            leaked_markers(self.conn),
            [],
            "quoted column label, type, tab, SQL, and linked name must be stored "
            "as text. The import ran those quotes as SQL:\n"
            + "\n".join(getattr(self, "_statements", [])),
        )
        row = self.conn.execute(
            """
            select col_label, col_type, use_component, tab_name, col_kind,
                   sql_text, linked_col_name
            from ud_cols
            """
        ).fetchone()
        self.assertIsNotNone(row, "a DBA import of a legal column name should save the column")
        self.assertEqual(
            row,
            (
                fields["col_label"],
                fields["col_type"],
                fields["use_component"],
                fields["tab_name"],
                fields["col_kind"],
                fields["sql_text"],
                fields["linked_col_name"],
            ),
        )

    def test_quote_in_column_name_does_not_execute(self):
        path = Path("/tmp/ud_form_col_name_quote.xml")
        payload = "N'||(SELECT itemno FROM arinvt)||'"
        write_xml(path, col_name=payload, col_label="Label")
        import_xml(self.conn, path, is_dba=True)
        self.assertEqual(leaked_markers(self.conn), [])
        if original_form_remains(self.conn):
            self.assertEqual(
                self.conn.execute("select count(*) from ud_cols").fetchone()[0],
                0,
            )
        else:
            stored = self.conn.execute("select col_name from ud_cols").fetchone()
            self.assertIsNotNone(stored)
            self.assertIn(stored[0], (payload, payload.strip().upper()))

    def test_illegal_column_name_is_rejected_before_delete(self):
        for name in ("USER-1", "USER1 FROM arinvt"):
            with self.subTest(name=name):
                self.conn.close()
                self.conn = new_database()
                path = Path("/tmp/ud_form_bad_column.xml")
                write_xml(path, col_name=name, col_label="Label")
                import_xml(self.conn, path, is_dba=True)
                self.assertTrue(
                    original_form_remains(self.conn),
                    f"{name!r} fails the letter, digit, and underscore check and "
                    "must be rejected before delete from ud_tables",
                )
                self.assertEqual(
                    self.conn.execute("select count(*) from ud_cols").fetchone()[0],
                    0,
                )
                self.assertEqual(leaked_markers(self.conn), [])

    def test_non_dba_picklist_sql_does_not_run_when_dropdown_opens(self):
        path = Path("/tmp/ud_form_picklist.xml")
        write_xml(
            path,
            col_name="USER1",
            col_kind="P",
            use_component="DROP-DOWN",
            sql_text="select itemno from arinvt",
        )
        import_xml(self.conn, path, is_dba=False)
        web = strip_comments(WEB_FIELDS.read_text(encoding="latin1", errors="replace"))
        body = extract_routine(web, "TFrmUsr_Flds.ComboBoxDropDownInvokePicklist")
        opened = open_picklist(self.conn, body)
        self.assertFalse(
            any(INVENTORY_MARKER in str(value) for row in opened for value in row),
            "opening the drop-down must not run picklist SQL a non-DBA imported",
        )

    def test_desktop_form_open_does_not_run_non_dba_calc_sql(self):
        path = Path("/tmp/ud_form_calc.xml")
        write_xml(
            path,
            col_name="USER1",
            col_kind="C",
            sql_text="select itemno from arinvt",
        )
        import_xml(self.conn, path, is_dba=False)
        desktop = strip_comments(DESKTOP_FIELDS.read_text(encoding="latin1", errors="replace"))
        body = extract_routine(desktop, "TFrmUsr_Flds.OpenUD_View")
        opened = open_calc_fields(self.conn, body)
        self.assertFalse(
            any(INVENTORY_MARKER in str(value) for row in opened for value in row),
            "opening the desktop user-defined form must not run calc SQL a non-DBA imported",
        )

    def test_web_form_open_does_not_run_imported_calc_sql_for_non_dba(self):
        path = Path("/tmp/ud_form_web_calc.xml")
        write_xml(
            path,
            col_name="USER1",
            col_kind="C",
            sql_text="select name from erp_customer",
        )
        import_xml(self.conn, path, is_dba=False)
        web = strip_comments(WEB_FIELDS.read_text(encoding="latin1", errors="replace"))
        body = extract_routine(web, "TFrmUsr_Flds.OpenUD_View")
        opened = open_calc_fields(self.conn, body)
        self.assertFalse(
            any(CUSTOMER_MARKER in str(value) for row in opened for value in row)
        )

    def test_entity_encoded_quote_is_still_text(self):
        path = Path("/tmp/ud_form_entity.xml")
        # A literal apostrophe written as a character reference, decoded before the insert.
        path.write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<ud_form>
  <ud_tables><ud_tables_row>
    <form_caption>Imported</form_caption>
    <menu_caption>Imported</menu_caption>
  </ud_tables_row></ud_tables>
  <ud_tabsheet><ud_tabsheet_row>
    <id>3</id><name>SHEET1</name><caption>Sheet</caption><seq>1</seq>
    <ud_groupbox><ud_groupbox_row>
      <id>7</id><name>BOX1</name><caption>Box</caption>
      <row_num>1</row_num><col_num>1</col_num>
    </ud_groupbox_row></ud_groupbox>
  </ud_tabsheet_row></ud_tabsheet>
  <ud_cols><ud_cols_row>
    <col_name>USER1</col_name>
    <col_label>X&apos;||(SELECT itemno FROM arinvt)||&apos;</col_label>
    <col_type>C</col_type><seq>1</seq>
    <use_component></use_component><tab_name></tab_name>
    <col_kind>D</col_kind><sql_text></sql_text>
    <linked_col_name></linked_col_name>
    <ud_groupbox_id>7</ud_groupbox_id><groupbox_seq>1</groupbox_seq>
  </ud_cols_row></ud_cols>
</ud_form>
""",
            encoding="utf-8",
        )
        import_xml(self.conn, path, is_dba=True)
        self.assertEqual(leaked_markers(self.conn), [])
        row = self.conn.execute("select col_label from ud_cols").fetchone()
        self.assertIsNotNone(row)
        self.assertIn("SELECT itemno FROM arinvt", row[0])
        self.assertNotIn(INVENTORY_MARKER, row[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
