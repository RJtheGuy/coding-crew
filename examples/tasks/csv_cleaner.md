Create a Python package `csvclean` that cleans a CSV of customers:
- trims spaces in every cell, lower-cases emails, drops exact duplicate rows
- validates that `age` is an integer between 0 and 120; invalid rows go to a separate "rejected" list with the reason
- a function `clean(path) -> (rows, rejected)` and a CLI that writes clean.csv and rejected.csv
Use only the standard library. Include pytest tests (use tmp_path) and a README.
