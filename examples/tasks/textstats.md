Create a small Python package `textstats`:
- `word_count(text)` -> number of words (any whitespace separates words; empty text = 0)
- `char_count(text)` -> number of characters, not counting whitespace
- `top_words(text, n=3)` -> the n most common lowercase words with counts
- a command line `python -m textstats.cli FILE` printing words, chars and top words
Include pytest tests and a short README.
