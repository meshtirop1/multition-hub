# Divisions

Multition is the group. Health Tech, Agriculture, Transport and Tourism are divisions: rows in a registry, each with its own address, colours and modules. A division is not a client organization. Do not use it to keep one client's data from another.

## Add a division

1. Open Admin, Divisions, Add.
2. Fill in the name, menu label, address, two colours, picture language, modules and manager.
3. Write the words of its home page under "Home page texts" on the same form. See "The home page" below.
4. Leave the status on Draft while you prepare it. Set it to Live to publish `/<address>/`.

No code and no deployment are needed. The form refuses:

- an address the site already uses, or one kept for later such as `ai` and `cloud`. The list is read from the real URL patterns (`divisions/addresses.py`)
- a main colour on which white text falls below 4.5:1, or a tint on which the main colour or any other text colour of the site does (`TEXT_ON_TINT` in `divisions/theme.py`)
- a new address for a division that is live

### Regulated

Tick "regulated" for a division that works with medical data. It decides which AI models the division may list and who has to sign their releases, see "Kinds of data" in [AI_RELEASES.md](AI_RELEASES.md). An app with a rule that rests on it calls `register_regulated_check`, so that nobody switches it under existing records.

### Its journals

Every division has its own journals. `python manage.py open_department_journals` opens the first ones of Agriculture, Transport and Tourism (`publishing/department_journals.py`). It never changes a journal that exists. Their editorial boards say "position open" until real people are named in the admin, so name an editor before you invite papers. Switch off "takes new papers" on a journal that is not ready.

Lists and forms show journals under the name of their division: use `Journal.objects.public().by_division()`.

A division that still owns records cannot be deleted. Set it to Draft instead.

## The group home page

`/` shows one panel for each live division, in menu order. The panel's sentence and short points are the fields "introduction" and "highlights" in Admin, Divisions. Nothing else is needed for a new division.

The other words are edited in Admin, Site Pages, Home. `website/home.py` says where each link leads. "I want to rent a model" leads to the AI cloud, else to the AI models of the first live division that has some, else to its products, else to the contact form.

The page makes two statements, each with its own condition. "No model is for sale yet" goes when a public model package can really be sold. "None of our work is a cleared medical device" goes when a product of a regulated division, published or not, has the stage "authorized".

## Read divisions in code

Use `divisions.services`. It returns normal `Division` objects from a cache, so none of these query the database per division. A request reads the cache once and keeps that answer until it ends or changes a division itself (`divisions/middleware.py`). Celery tasks, commands and the shell ask the cache each time.

| Function | Returns |
| --- | --- |
| `live_divisions()` | Live divisions in menu order |
| `live_division(slug)` | One live division, or `None` |
| `visible_modules(division)` | Modules that are on and have something published |
| `division_menu(division)` | List of `{'key', 'label', 'url'}` for those modules |
| `module_url(division, 'journals')` | `/health/journals/` |
| `module_is_on(division, 'services')` | Whether staff switched the module on, published or not |
| `first_module_url('products')` | That module in the first live division that shows it, or an empty string |
| `module_action_url('journals')` | Where a visitor starts, such as the form for a new paper |
| `module_highlights(division, 'products', 8)` | The first public records of a visible module |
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

The migrations that filled these columns did so in one step per table, which was fine because the tables are small. On a large table, add the column empty, fill it in batches in a migration with `atomic = False`, and make it required in a third one, so that visitors do not wait on a locked table.

An internship position takes its division from its programme. A position without a programme belongs to no division page.

## What visitors may see

Records of a division that is not live are not public. Records without a division are. The rule is written once, in `divisions/visibility.py`, and every public page, form, sitemap, feed and API starts from `Model.objects.public()`:

```python
class DatasetQuerySet(DivisionRecordQuerySet):
    division_path = 'project__division'          # leave out when the model has its own "division"

    def public(self):
        return self.in_public_division().filter(is_published=True)

class Dataset(models.Model):
    ...
    objects = DatasetQuerySet.as_manager()       # no migration needed
```

For one record in hand use `is_public_division(division)`. Staff pages and a person's own records keep using `objects.filter(...)`. A test in `divisions/tests_visibility.py` fails until a new model with a division has `public()`. Add the new pages and a record to the test that walks the public addresses there too.

What was given to the world stays, also when a division goes back to draft:

| Stays | Because |
| --- | --- |
| Published articles, their files and issues, and the pages of a journal that has any | Papers and DOIs are permanent. The journal takes no new papers: `Journal.objects.accepting_submissions()` |
| Research publications with the status "published" | The same |
| Certificates, their verification and the public page of an intern who holds a valid one | A certificate can always be verified |
| What authors, applicants and interns already have in their portals | It is theirs. An author can edit a saved draft, but not submit it while the journal is closed |

## Plug a module in

Each module app has a `division_modules.py`, called from its `AppConfig.ready`:

```python
register_module(
    'journals',
    published_division_ids=divisions_with_journals,  # one query: ids of divisions with a public journal
    watches=[Journal],                               # saving one of these refreshes the menus
    view='publishing.division_views.journals',       # optional: draws /<division>/journals/
    highlights=journal_highlights,                   # optional: the first records for the home page
    action='publishing:submit_manuscript',           # optional: URL name of the page where a visitor starts
)
```

The keys are `services`, `products`, `research`, `journals`, `internships`, `ai_models` and `news`. In addresses `ai_models` becomes `ai-models`.

- `view` is called as `view(request, division)`. It is only called when the module is visible, so a page never opens on an empty module. Without `view`, a placeholder is shown. Pages that list records use `render_module_list`, see "Add a module list page".
- `highlights(division_id, limit)` returns a list of `Highlight(title, url, text, note)` from one query. The home page never reads another app's tables.
- Until an app registers a module, that module stays hidden, even when switched on.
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

A list of records of several divisions includes `divisions/partials/themes.html` with `records` in the head. It makes one class for each division, `mt-division--<address>`, that sets these variables. Never write a division's colour in a template. Without the partial the variables hold the group navy, so the same styles work on group pages. `division.motif` says which drawing to use: `signal`, `field`, `route`, `trail` or `plain`. A template must handle `plain`, because new divisions use it.

Three of them have a living scene on the front page: `route` a street, `field` a farm, `trail` a safari and a beach. `divisions/js/scene-kit.js` holds what they share (camera, light, people, animals, sound, buttons) and each scene is a file of its own that calls `multitionScene.start`. Everything is drawn and played by our code: no pictures, recordings or libraries are loaded. Sound starts only after a press on its button. The scene stops when it is off the screen, stands still for visitors who switched off animations, and leaves the still drawing for print and for browsers without JavaScript. `divisions/js_checks` runs the scenes without drawing them, to prove that nobody is hit and nothing gets stuck.

The colours are stored on `Division`. `DivisionTheme` is a small read-only object built from them, not a second table, so there is one place to edit them.

`LIVE_DIVISIONS` is available in every template for the top menu: `{% for item in LIVE_DIVISIONS %}<a href="{{ item.get_absolute_url }}">{{ item.nav_label }}</a>{% endfor %}`.

## The home page

`divisions/home.py` decides what `/<division>/` shows. The template is `templates/divisions/home/<picture language>.html`; `plain.html` is the base of the others and the fallback. Never test for a division's address in a template.

The words are `HomeBlock` rows, edited on the division's admin page. Each row has a section, a title, a text, a note and a button text. A division can have many services and one row of every other section.

The rows of the section "Services" stand in until the division has an active service in the services app, see [SERVICES.md](SERVICES.md). From then on the home page shows the services themselves and ignores the rows. Do not build anything else on them.

| Section | Shown when |
| --- | --- |
| Opening | Always. Without words it shows the division's name |
| Services | The services module is on, and the division has an active service or at least one row is written |
| Products, Journals, Internships | The module is visible. The records come from the app that owns them |
| Promise | It is written |
| Journal in preparation | It is written, the journals module is on and the division has no open journal yet |

A journal in preparation is text, not a `Journal` row. Switching `Journal.is_active` off hides a journal and all its articles, and it cannot say whether the journal opens later. A journal that has closed keeps it on and switches off "Takes new papers". Add the row when the journal opens; the text then hides itself.

Write only what is true today. Do not write counts, clients or results that the database does not hold.

A new picture language needs a choice in `Division.Motif`, a template that extends `plain.html`, and a drawing in `templates/divisions/home/drawings/`. A drawing is hidden from screen readers unless it says something the text does not.

## Public pages

The public design has one style sheet, `static/css/public.css`, and one script, `static/js/public.js`. Pages work without the script.

| Extend | For | Header and footer |
| --- | --- | --- |
| `base_site.html` | Pages of the whole group | Group menu, group footer |
| `base_division.html` | Any page of one division | Navy bar, division bar with its own menu, division footer |
| `website/page_base.html` | The website's other pages: about, contact, products, news, legal pages. Pass `**division_frame(division_id)` for a page of one division | Group menu, group footer |
| `base_app.html`, `base_workspace.html`, `base_partner.html` | Signed-in pages; `static/css/portal.css` gives all of them one look | Menu at the side or top, no public header or footer |

The public frames share the page head in `base_document.html`: titles, social tags and structured data. Do not extend that file directly.

### Add a division page

```python
def journals(request, division):          # the view named in register_module(view=...)
    seo = build_page_seo_bundle(request, title=f'Journals | {division.full_name}', description='...')
    return render(request, 'publishing/division_journals.html', {**division_context(division), 'journals': ..., **seo})
```

```django
{% extends 'base_division.html' %}
{% block content %}
  <section class="mt-section">
    <section class="mt-wrap mt-stack mt-stack--loose">
      <h2 class="mt-heading">Journals</h2>
      ...
    </section>
  </section>
{% endblock %}
```

- `division_context(division)` fills the header, menu, colours, footer and the request link (`division_request_url`, `division_request_label`). Without it the page has no division bar.
- The menu shows a module by itself once it has something published. Do not write menu links in a template.
- Search engines are told to index a page unless `page_seo.robots` says otherwise.

| Block | Use |
| --- | --- |
| `content` | The page, inside `<main>` |
| `title`, `meta_description`, `meta_robots`, `canonical_url`, `og_*`, `twitter_*` | Only when `page_seo` is not enough |
| `page_css`, `page_js` | A page's own style sheet or script. Loaded after the shared ones |
| `extra_head` | Anything else in the head |
| `base_css` | The older `multition.css`, for older pages only |

### Add a module list page

`render_module_list` in `divisions/listing.py` does what every list page needs: 20 records a page, the title, one search address for each page (any other address of the list is not indexed), the list for search engines, and a plain message when the last record has just gone.

```python
def journals(request, division):
    return render_module_list(
        request, division, Module.JOURNALS, 'publishing/division_journals.html',
        records=Journal.objects.public().filter(division=division).order_by('title', 'pk'),
        heading='Journals',
        description='...',
        link=lambda journal: (journal.title, journal.get_absolute_url()),   # leave out if there is no public page
    )
```

The template extends `base_division_list.html` and fills the block `records`, looping over `page_obj`. `intro`, `more` (a link under the page links) and `after_records` are optional. Give `records` a fixed order, and fetch related rows with it so the number of queries does not grow. `partials/site/pagination.html` draws the page links and works on any page of the public design that has `page_obj` and `list_url`.

| Page | What it shows |
| --- | --- |
| Products | The stage saved on each product. The table of stages comes from Admin, Site Pages, Solutions & Products, section group `taxonomy`. It speaks about clinical approval, so only regulated divisions show it. The other fields of that Site Page are no longer shown |
| Journals | Journals that take submissions. A journal has no "in preparation" state yet |
| Research | Public studies, without links, because a study has no public page |
| Internships | Public positions open today, through their programme |
| AI models | Name, kind of data, what answers today, and whether it can be sold. No prices or descriptions. The clinical notice is for medical models |
| News | News of this division. News without a division is on `/insights/` |

### Addresses that moved

`/technologies/` is a permanent redirect to `/health/products/` and keeps its parameters. While Health has no published product it leads to the home page for the time being. Product pages stay at `/technologies/<slug>/`. In templates use `PRODUCTS_URL`, in code `products_url()`, never the old address. They lead to the products of the first live division that has some.

`/partner-portal/` moves to `/cloud/` when that page exists. `divisions/tests_addresses.py` proves that every public address from before divisions still works. Add a line there when an address moves.

### Components

Class names start with `mt-`. The size, spacing and colour variables are at the top of `public.css`.

| Class | Use |
| --- | --- |
| `mt-section` with one `mt-wrap` inside | A full-width band and the 1200px column. Colours: `--soft`, `--mist`, `--tint`, `--division`, `--deep`, `--navy` |
| `mt-stack`, `mt-stack--loose` | Even space between children |
| `mt-columns` | Two columns that become one on phones |
| `mt-split` | Text on the left, a button on the right |
| `mt-hero`, `mt-title`, `mt-lead` | Opening band with the page's only `<h1>`. A drawing goes after the `mt-wrap` |
| `mt-heading`, `mt-head` | Section title, and a title with a link beside it |
| `mt-button` | Main button in the division colour. `--light` on coloured bands, `--outline`, `--small` |
| `mt-list` | Names between thin lines |
| `mt-rows` | Rows of heading, text and note |
| `mt-terms` | Short heading and explanation, one pair per item |
| `mt-paths` | Large links |
| `mt-table` | Table that stacks on phones. Give each `<td>` a `data-label` |
| `mt-cover` | Journal cover |
| `mt-panels`, `mt-panel` | The coloured division panels |
| `mt-notice` | A statement that must not be missed |
| `mt-facts` | Short facts about one record |
| `mt-row-title` | Title of a record in `mt-rows` |
| `mt-prose` | Text from the admin, drawn with `render_cms_body` |
| `mt-draw` | A line that draws itself once. Needs `pathLength="1"`. Stays still when reduced motion is asked for |
| `mt-appear` | A part that fades in after a line. `--mt-delay` sets the start of both |

Rules:

- Read a division's colour only from `--division`, `--division-tint`, `--division-deep` and `--division-on`.
- Links and buttons in menus are at least 44px high. No page scrolls sideways at 360px.
- Put styles for one page in that app's own file through `page_css`. Add to `public.css` only what several pages use.

### Menus and sign-in

`website/navigation.py` is the one place that decides which links the frame shows. "AI cloud" appears by itself when a page answers at `/ai/`. Draft divisions are never listed.

"Sign in" opens a short list with one choice for each portal, because publishing, internships and the staff workspace keep separate accounts and sessions.

"Request a service" leads to the form of the services app once the division has an active service. Until then it leads to the contact form, which files the message under the division and offers only the products of that division. It reads "Contact us" when the services module is off. `service_request_url` in `divisions/services.py` holds that address.

## New texts on a site that already runs

The words of the public pages live in the database, so a new default in `website/cms_defaults.py` does not reach a site that already has them. `python manage.py update_public_texts` replaces a text only where it is still the first text that we wrote (`website/public_texts.py` holds its fingerprint). Words that somebody edited in Admin stay. Try it first with `--dry-run`. `seed_multition` does the same.
