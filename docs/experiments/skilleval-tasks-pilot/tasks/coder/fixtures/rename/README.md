# textkit

Text helpers shared by the newsletter tools. Standard library only.

```python
import textkit

textkit.squeeze("  two\n lines ")        # "two lines"
textkit.make_slug("Crème brûlée, twice")  # "creme-brulee-twice"
```

Run the tests with `python3 -m unittest discover -s tests -q`.
