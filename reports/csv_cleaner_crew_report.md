# Crew report

**Task:** Create a Python package `csvclean` that cleans a CSV of customers:
- trims spaces in every cell, lower-cases emails, drops exact duplicate rows
- validates that `age` is an integer between 0 and 120; invalid rows go to a separate "rejected" list with the reason
- a function `clean(path) -> (rows, rejected)` and a CLI that writes clean.csv and rejected.csv
Use only the standard library. Include pytest tests (use tmp_path) and a README.


**Status:** failed  
**Rounds:** 3  
**Tests:** 2 failed, 5 passed in 0.03s (docker:crew-sandbox:latest)  
**Exported to:** -

## Subtasks

| Id | Skill | Title | Files |
| --- | --- | --- | --- |
| csv_io | data_engineer | Implement CSV I/O and data cleaning logic | csvclean/csv_io.py, csvclean/__init__.py |
| cli | python_dev | Implement CLI for CSV cleaning | csvclean/cli.py |
| tests_core | test_writer | Write tests for core functionality | tests/test_csv_io.py |
| docs_writer | docs_writer | Write README and usage documentation | README.md |

## Team

| Worker | Subtasks |
| --- | --- |
| data_engineer#1 | csv_io |
| python_dev#1 | cli |
| test_writer#1 | tests_core |
| docs_writer#1 | docs_writer |

Skipped (skill off): none  
Conflicts: none

## Review issues

- none

## Trace

```
  #  agent                          ms  note
  1  planner                      7578  4 subtasks: csv_io(data_engineer), cli(python_dev), tests_core(test_writer), docs_writer(docs_writer)
  2  staff                           0  team: data_engineer ×1, python_dev ×1, test_writer ×1, docs_writer ×1
  3  worker                       4084  data_engineer#1: wrote ['csvclean/__init__.py', 'csvclean/csv_io.py']
  4  worker                       7412  python_dev#1: wrote ['csvclean/cli.py']
  5  worker                       4957  test_writer#1: wrote ['tests/test_csv_io.py']
  6  worker                       5894  docs_writer#1: wrote ['README.md'], refused ['Help']
  7  integrate                       0  5 files in project, 5 written this round
  8  tester                        819  [docker:crew-sandbox:latest] 1 error in 0.11s
  9  reviewer                        0  tests failing; 0 rule issues; model review skipped
 10  decide                          0  round 2: fixes for ['data_engineer#1', 'test_writer#1']
 11  fix                             0  sending feedback to 2 worker(s)
 12  worker                      11000  data_engineer#1: wrote nothing, refused ['tests/test_csv_io.py']
 13  worker                       5606  test_writer#1: wrote ['tests/test_csv_io.py']
 14  integrate                       0  5 files in project, 1 written this round
 15  tester                        708  [docker:crew-sandbox:latest] 3 failed, 4 passed in 0.03s
 16  reviewer                        0  tests failing; 0 rule issues; model review skipped
 17  decide                          0  round 3: fixes for ['data_engineer#1', 'test_writer#1']
 18  fix                             0  sending feedback to 2 worker(s)
 19  worker                       4058  data_engineer#1: wrote ['csvclean/csv_io.py']
 20  worker                       9833  test_writer#1: wrote ['tests/test_csv_io.py']
 21  integrate                       0  5 files in project, 2 written this round
 22  tester                        721  [docker:crew-sandbox:latest] 2 failed, 5 passed in 0.03s
 23  reviewer                        0  tests failing; 0 rule issues; model review skipped
 24  decide                          0  still failing after 3 rounds -> report
     total                       62670
```
