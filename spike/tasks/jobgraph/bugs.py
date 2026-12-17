"""Builds repo/jobgraph (the agent's starting code) from solution/jobgraph by applying bugs.

Each bug is independent, so difficulty can be tuned by choosing which ones to apply:
    uv run spike/tasks/jobgraph/bugs.py            # all bugs
    uv run spike/tasks/jobgraph/bugs.py --skip J7 J12
The agent never sees this file: its workspace is a copy of repo/ only.
"""

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = "jobgraph"

# id: (file, old text, new text, which tests catch it)
BUGS: dict[str, tuple[str, str, str, str]] = {
    "J1": ("graph.py", """            seen.add(cur)
            stack.extend(self.dependents(cur))""", "            seen.add(cur)",
           "hidden: downstream count is transitive"),
    "J2": ("graph.py", """            seen.add(cur)
            stack.extend(self.jobs[cur].deps)""", "            seen.add(cur)", "hidden: subgraph is transitive"),
    "J3": ("graph.py", "                g.jobs[name] = job", "                g.add_job(name, job.deps)",
           "hidden: subgraph keeps attributes"),
    "J4": ("graph.py", "if not isinstance(duration, int) or duration < 1:", "if duration < 0:",
           "hidden: duration must be positive"),
    "J5": ("scheduler.py", "    priority = -job.priority\n", "    priority = 0\n", "visible: priority first"),
    "J6": ("scheduler.py", "return (priority, fanout, job.name)", "return (priority, fanout)",
           "hidden: name breaks ties"),
    "J7": ("scheduler.py", """        if not ready:
            raise CycleError(f"cannot schedule (cycle): {', '.join(sorted(remaining))}")""",
           """        if not ready:
            break""", "hidden: cycle raises, no partial schedule"),
    "J8": ("scheduler.py", """            if job.resources & held:
                continue
            batch.append(job)""", """            if job.resources & held:
                break
            batch.append(job)""", "hidden: resource conflict skips"),
    "J9": ("scheduler.py", "ready = [job for job in remaining.values() if all(dep in finished for dep in job.deps)]",
           "ready = [job for job in remaining.values() if all(dep not in remaining for dep in job.deps)]",
           "hidden: running dependency doesn't count"),
    "J10": ("scheduler.py", "held: set[str] = set().union(*(graph.jobs[n].resources for n in running))",
            "held: set[str] = set()", "hidden: resource held by running job"),
    "J11": ("scheduler.py", "for job in _ordered(graph, ready):  # same order as schedule()",
            "for job in ready:", "hidden: simulate uses priority order"),
    "J12": ("scheduler.py", "return max((end for _, end in simulate(graph, workers).values()), default=0)",
            "return max(end for _, end in simulate(graph, workers).values())", "hidden: makespan of empty graph"),
    "J13": ("paths.py", "best[name] = (length + job.duration, path + [name])", "best[name] = (length + 1, path + [name])",
            "visible: critical path uses durations"),
    "J14": ("paths.py", "    return (-entry[0], entry[1])", "    return (-entry[0],)",
            "hidden: critical path tie broken by names"),
    "J15": ("graph.py", "return sorted(job.name for job in self.jobs.values() if name in job.deps)",
            "return [job.name for job in self.jobs.values() if name in job.deps]", "hidden: dependents sorted"),
    "J16": ("paths.py", "        ready.sort()\n", "", "hidden: topo order by name"),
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
