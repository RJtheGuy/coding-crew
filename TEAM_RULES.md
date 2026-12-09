# Team rules (every worker and the reviewer receive these)

1. Python 3.12, standard library first. Add a dependency only if the task needs it, and say so.
2. Small functions with type hints and a one-line docstring.
3. Every module in the package is covered by pytest tests in tests/.
4. Tests import the package by name (`from pkg.module import fn`); the project root is on the path.
5. No eval/exec, no os.system, no subprocess with shell=True, no network calls in tests.
6. No secrets, tokens or passwords in code. Read them from environment variables.
7. Files are UTF-8, paths are relative to the project root, never absolute.
8. Write only the files you were assigned. CONTRACT.md is the shared truth: follow its names, paths and signatures exactly. If something outside your files is wrong, say so instead.
9. Code must run inside a container with no network and a read-only home: no downloads at runtime.
