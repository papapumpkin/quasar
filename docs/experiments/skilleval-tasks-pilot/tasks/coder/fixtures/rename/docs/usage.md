# Using textkit

## Slugs

`textkit.make_slug(title)` gives the last part of an archive link:

```python
link = "/archive/" + textkit.make_slug(issue.title)
```

`make_slug` drops accents and punctuation, so two titles that differ only in
those give the same slug.

## Whitespace

`textkit.squeeze(text)` collapses runs of whitespace before text is stored.
