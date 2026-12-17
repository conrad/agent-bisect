"""Builds repo/confload (the agent's starting code) from solution/confload by applying bugs.

Each bug is independent, so difficulty can be tuned by choosing which ones to apply:
    uv run spike/tasks/confload/bugs.py            # all bugs
    uv run spike/tasks/confload/bugs.py --skip C7 C12
The agent never sees this file: its workspace is a copy of repo/ only.
"""

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = "confload"

# id: (file, old text, new text, which tests catch it)
BUGS: dict[str, tuple[str, str, str, str]] = {
    "C1": ("loader.py", "target = path.parent / entry.path", "target = Path(entry.path)",
           "hidden: relative include from including file"),
    "C2": ("parser.py", 'Value(last.value.text + " " + line)', 'Value(last.value.text + "\\n" + line)',
           "visible: continuation lines"),
    "C3": ("interp.py", r'_TOKEN = re.compile(r"\$\$|\$\{([^}]*)\}")', r'_TOKEN = re.compile(r"\$\{([^}]*)\}")',
           "hidden: $$ escape"),
    "C4": ("interp.py", """            if target in stack:
                names = [f"{s}.{k}" for s, k in (*stack, target)]
                raise ConfigError(f"reference cycle: {' -> '.join(names)}")
""", "", "hidden: reference cycle"),
    "C5": ("interp.py", "target = (section, ref)", 'target = ("default", ref)', "hidden: ${key} shorthand"),
    "C6": ("interp.py", """        value = env.get(name, "")
        if value:
            return value""", """        value = env.get(name, "")
        if name in env:
            return value""", "hidden: env fallback when empty"),
    "C7": ("parser.py", """            out.append(_ESCAPES[nxt])
            i += 2""", """            out.append(_ESCAPES[nxt])
            i += 1""", "hidden: double-quoted escapes"),
    "C8": ("interp.py", """        if v.literal:
            result = v.text
        else:
            result = expand(v.text, section, (*stack, (section, key)))""",
           "        result = expand(v.text, section, (*stack, (section, key)))", "visible: single-quoted is literal"),
    "C9": ("loader.py", "values.update(effective(parent, (*chain, name)))", "values.update(raw.get(parent, {}))",
           "hidden: inheritance is transitive"),
    "C10": ("loader.py", """        if name in chain:
            raise ConfigError(f"inheritance cycle: {' -> '.join((*chain, name))}")
""", "", "hidden: inheritance cycle"),
    "C11": ("loader.py", "raw.get(e.section, {}).pop(e.key, None)", "del raw[e.section][e.key]",
            "hidden: unset of missing key"),
    "C12": ("loader.py", """            if entry.optional and not target.exists():
                continue
""", "", "hidden: optional include"),
    "C13": ("loader.py", """    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"no such config file: {path}") from None""", "    text = path.read_text()",
            "hidden: missing include is a ConfigError"),
    "C14": ("getters.py", "word = value.strip().lower()", "word = value.strip()", "hidden: get_bool ignores case"),
    "C15": ("getters.py", 'return [item.strip() for item in value.split(",") if item.strip()]',
            'return [item.strip() for item in value.split(",")]', "hidden: get_list drops empty items"),
    "C16": ("getters.py", "    except ValueError:\n", "    except TypeError:\n", "hidden: get_int raises ConfigError"),
    "C17": ("interp.py", 'section, _, key = ref.rpartition(".")', 'section, _, key = ref.partition(".")',
            "hidden: section names with dots"),
    "C18": ("parser.py", """            if raw[i + 1:].strip():
                raise ConfigError(f"{where}: text after the closing quote")
""", "", "hidden: text after closing quote"),
}


def build(skip: set[str]) -> None:
    src, dst = HERE / "solution" / PKG, HERE / "repo" / PKG
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    for bug_id, (fname, old, new, _) in BUGS.items():
        if bug_id in skip:
            continue
        f = dst / fname
        text = f.read_text()
        assert text.count(old) == 1, f"{bug_id}: anchor not found exactly once in {fname}"
        f.write_text(text.replace(old, new))
    print(f"applied: {sorted(set(BUGS) - skip)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", nargs="*", default=[])
    build(set(ap.parse_args().skip))
