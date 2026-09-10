"""Execute Python code cells once without requiring Jupyter packages."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import traceback
from pathlib import Path


def main(source: str, destination: str) -> None:
    source_path = Path(source).resolve()
    destination_path = Path(destination).resolve()
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    notebook = json.loads(source_path.read_text(encoding="utf-8"))
    namespace = {"__name__": "__main__"}
    failure = None
    for execution_count, cell in enumerate(
        (cell for cell in notebook["cells"] if cell.get("cell_type") == "code"), start=1
    ):
        cell["execution_count"] = execution_count
        print(f"[cell {execution_count}] start", flush=True)
        stream = io.StringIO()
        try:
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                exec(compile("".join(cell.get("source", [])), str(source_path), "exec"), namespace)
            text = stream.getvalue()
            cell["outputs"] = ([{"name": "stdout", "output_type": "stream", "text": text.splitlines(True)}] if text else [])
            if text:
                print(text, end="", flush=True)
            print(f"[cell {execution_count}] done", flush=True)
        except Exception as exc:
            text = stream.getvalue()
            cell["outputs"] = []
            if text:
                cell["outputs"].append({"name": "stdout", "output_type": "stream", "text": text.splitlines(True)})
                print(text, end="", flush=True)
            cell["outputs"].append({
                "ename": type(exc).__name__, "evalue": str(exc), "output_type": "error",
                "traceback": traceback.format_exc().splitlines(),
            })
            print(f"[cell {execution_count}] failed: {type(exc).__name__}: {exc}", flush=True)
            failure = exc
            break
    destination_path.write_text(json.dumps(notebook, indent=1, default=str), encoding="utf-8")
    if failure is not None:
        raise failure


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: execute_notebook.py INPUT.ipynb OUTPUT.ipynb")
    main(sys.argv[1], sys.argv[2])
