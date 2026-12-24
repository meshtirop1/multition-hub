# Divisions

Multition is the group. Health Tech, Agriculture and Transport are divisions: rows in a registry, each with its own address, colours and modules. A division is not a client organization. Do not use it to keep one client's data from another.

## Add a division

1. Open Admin, Divisions, Add.
2. Fill in the name, menu label, address, two colours, picture language, modules and manager.
3. Leave the status on Draft while you prepare it. Set it to Live to publish `/<address>/`.

No code and no deployment are needed. The form refuses:

- an address the site already uses, or one kept for later such as `ai` and `cloud`. The list is read from the real URL patterns (`divisions/addresses.py`)
- a main colour on which white text falls below 4.5:1, or a tint on which text in the main colour does
- a new address for a division that is live

A division that still owns records cannot be deleted. Set it to Draft instead.

## Read divisions in code

Use `divisions.services`. It returns normal `Division` objects from a cache, so none of these query the database per division.

| Function | Returns |
| --- | --- |
| `live_divisions()` | Live divisions in menu order |
| `live_division(slug)` | One live division, or `None` |
| `visible_modules(division)` | Modules that are on and have something published |
| `division_menu(division)` | List of `{'key', 'label', 'url'}` for those modules |
| `module_url(division, 'journals')` | `/health/journals/` |
| `division_context(division)` | Template context, see below |
| `invalidate_divisions()` | Refreshes the cache after the current transaction commits |

Saving or deleting a division, a module switch or watched content refreshes the cache by itself. `QuerySet.update()` and `bulk_create()` do not: call `invalidate_divisions()` after them. Otherwise the change shows within 10 minutes.

In tests, `multition.testing.health_division()` returns the Health division. After a test changes watched content, divisions are read from the database until its transaction ends, so nothing leaks into the next test. That adds a fixed number of queries per call, not one per row.

## Which records have a division

| Record | Can be empty | Why |
| --- | --- | --- |
| Product, Journal, InternshipProgram, ResearchStudy, ModelPackage | No | Each is offered by one division, and its pages, menu and colour depend on it |
| NewsArticle | Yes | Empty means news about the whole group |
| Inquiry | Yes | Empty means a message to the whole group. New ones take the division of the chosen product |
| Department | Yes | Empty means a shared department, such as finance |

An internship position takes its division from its programme. A position without a programme belongs to no division page.

## Plug a module in

Each module app has a `division_modules.py`, called from its `AppConfig.ready`:

```python
register_module(
    'journals',
    published_division_ids=divisions_with_journals,  # one query: ids of divisions with a public journal
    watches=[Journal],                               # saving one of these refreshes the menus
    view='publishing.division_views.journals',       # optional: draws /<division>/journals/
)
```

The keys are `services`, `products`, `research`, `journals`, `internships`, `ai_models` and `news`. In addresses `ai_models` becomes `ai-models`.

- `view` is called as `view(request, division)`. It is only called when the module is visible, so a page never opens on an empty module. Without `view`, a placeholder is shown.
- Until an app registers a module, that module stays hidden, even when switched on. `services` is waiting for its app.
- Division pages list a record and link to its permanent address. They never copy it.

## Colours in templates

Pass `division_context(division)` to `render`. It gives `division`, `division_menu` and `division_theme`. Then:

```django
{% block extra_head %}{% include 'divisions/partials/theme.html' %}{% endblock %}
```

| Variable | Use |
| --- | --- |
| `--division` | Main colour: buttons, headings, panels |
| `--division-tint` | Light background |
| `--division-deep` | Dark panel, worked out from the main colour |
| `--division-on` | Text on `--division` and `--division-deep` (white) |

Never write a division's colour in a template. Without the partial the variables hold the group navy, so the same styles work on group pages. `division.motif` says which drawing to use: `signal`, `field`, `route` or `plain`. A template must handle `plain`, because new divisions use it.

The colours are stored on `Division`. `DivisionTheme` is a small read-only object built from them, not a second table, so there is one place to edit them.

`LIVE_DIVISIONS` is available in every template for the top menu: `{% for item in LIVE_DIVISIONS %}<a href="{{ item.get_absolute_url }}">{{ item.nav_label }}</a>{% endfor %}`.

`static/css/pt-sans.css` declares the PT Sans font from our own files. No page loads it yet. Link it before using `font-family: "PT Sans"`.
