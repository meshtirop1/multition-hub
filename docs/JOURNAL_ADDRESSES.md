# A web address for each journal

A journal can have its own address, for example `health.multition.com`. It is an extra: a journal without one keeps
its page on the main site.

## What happens at such an address

- It shows the public pages of that one journal: the journal, its archive, its issues and its articles.
- Signing in, sending a paper, reviewing and paying stay on `multition.com`. A link to them leads there by itself.
  This keeps the sessions of the portals on one address.
- The old addresses of the journal and its articles lead to the new ones, so links and DOIs keep working.
- Search engines get one list of pages per journal, and each page is listed once.
- An article has one address. At the address of another journal, the article, its PDF files and its citation files lead
  to their own.

Every other name below the domain, such as an unknown word or `x.health.multition.com`, leads to the same public page
of the main site and has no other pages. `www` leads to the main site for good. A port, a last dot and capitals in the
name change nothing. Names outside the domain, such as the `127.0.0.1` of a health check, still get the main site.

| Page | Address |
| --- | --- |
| Journal | `health.multition.com/` |
| All issues | `health.multition.com/archive/` |
| One issue | `health.multition.com/volume/1/issue/2/` |
| Article | `health.multition.com/articles/<name of the article>/` |

## Give a journal its address

Open the journal in the admin and fill in **Own web address** with one word, such as `health`. Only somebody who may
give roles for the whole group can do this. Two journals cannot have the same word, and words such as `www`, `mail`,
`api` and `admin` are kept for Multition itself (`RESERVED_NAMES` in `publishing/journal_sites.py`).

If you change or empty the word later, the old address leads to the main site, not to the journal, and its old links to
articles stop working. Choose it once. The addresses on the main site, which DOIs use, always work.

## Switch it on for the server

Do these in this order. Until the last step nothing changes for visitors.

1. **DNS:** add a record for each journal, or one for `*.multition.com`, that points to the web server. Names that
   already have their own record keep it.
2. **Certificate:** it must cover the new names. One for `*.multition.com` needs a check through DNS.
3. **Web server:** let the site answer for the new names in the same way as for `multition.com`, with the original
   host name passed on and with the same static files.
4. **Settings:** add `.multition.com` (with the dot) to `DJANGO_ALLOWED_HOSTS`, set
   `JOURNAL_SITES_DOMAIN=multition.com` and `SITE_BASE_URL=https://multition.com`, and restart. `manage.py check --deploy`
   fails if the first one is missing. Links in emails, to payment and to ORCID use the last one, never the name in the
   request. The web server must not send `multition.com` on to `www.multition.com`, because `www` leads back.

The site already tells browsers to use only `https` for every name below `multition.com`, so an address without a
certificate does not open at all.

## Try it on your own computer

Set `JOURNAL_SITES_DOMAIN=localhost:8000` and `DJANGO_ALLOWED_HOSTS=.localhost,127.0.0.1`, give a journal the word
`health`, and open `http://health.localhost:8000/`.
