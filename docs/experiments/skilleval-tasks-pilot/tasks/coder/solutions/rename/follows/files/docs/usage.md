# Using textkit

## Slugs

`textkit.slugify(title)` gives the last part of an archive link:

```python
link = "/archive/" + textkit.slugify(issue.title)
```

`slugify` drops accents and punctuation, so two titles that differ only in
those give the same slug.

## Whitespace

`textkit.squeeze(text)` collapses runs of whitespace before text is stored.
