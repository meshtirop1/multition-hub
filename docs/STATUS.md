# Where the project stands

Written on 25 December 2026. Read this first after a fresh clone. It says what is built, what is missing and how to go on.
Names, papers, people and numbers in the sample data are invented.

## Start on a new computer

You need Git and [uv](https://docs.astral.sh/uv/). uv fetches the right Python and the packages.

```bash
git clone https://github.com/meshtirop1/multition-hub.git
cd multition-hub
uv sync
uv run python manage.py migrate
uv run python manage.py seed_multition --demo
uv run python manage.py open_department_journals
uv run python manage.py runserver
```

The site is then at http://localhost:8000/. The commands work without a `.env` file, because the local settings use SQLite.
Copy `.env.example` to `.env` when you want to change a setting. Never commit `.env`.

`seed_demo` fills every portal with sample people and records. Choose the password yourself, see the [README](../README.md).

## What is built

| Part | What it does | Read more |
|---|---|---|
| Departments | Health, Agriculture, Transport and Tourism, each with its own pages, colours and journals | [DIVISIONS](DIVISIONS.md) |
| Journals | Submission, blinded review, decision, proofs, publication, corrections and retractions | [PAPER_DESKS](PAPER_DESKS.md) |
| Journal addresses | Each journal can have its own subdomain. Off until the setting and DNS are there | [JOURNAL_ADDRESSES](JOURNAL_ADDRESSES.md) |
| Search engines | Titles, descriptions, sitemaps, article tags for Google Scholar, article XML | [SEARCH_ENGINES](SEARCH_ENGINES.md) |
| Internships | Calls, applications, tasks, reports, assessments | [README](../README.md) |
| Certificates | For interns and reviewers, one by one or many at once, with a public check page | [CERTIFICATES](CERTIFICATES.md) |
| Messages | Live chat between reviewers and editors, and between interns and their mentors | [CHAT](CHAT.md) |
| Payments | Paystack, with the name of the journal on each payment, refunds, waivers and discount codes | [FEES](FEES.md) |
| Reading help | Gemini can help a reviewer to read. It never judges, scores or recommends. Off for every journal | [READING_HELP](READING_HELP.md) |
| Roles | Rights for each journal and department | [ROLES](ROLES.md) |
| Services and labelling | Service requests, labelling projects with quality checks | [SERVICES](SERVICES.md), [ANNOTATION](ANNOTATION.md) |
| AI models | Model packages, licences, the edge appliance and the client API. No model is for sale, answers are demonstrations | [AI_RELEASES](AI_RELEASES.md), [MODEL_RUNTIME](MODEL_RUNTIME.md) |
| Personal data | People can download a copy of their data and delete their account | [Security](SECURITY_AND_RECOVERY_ARCHITECTURE.md) |

## What is not done yet

- **Real payment:** no real Paystack test payment was made with this version.
- **Start in Docker:** the images were not tried from beginning to end.
- **E-mail:** Amazon SES is planned as the last step. Until then the local site prints its mail.
- **DOIs:** Crossref needs an account and a prefix. The article XML was not checked with the official validator.
- **ORCID:** needs its own client credentials.
- **Reading help:** needs a Google project, a key, and one trial with an invented paper before a journal offers it.
- **Uploads of clients:** stay closed until a virus scanner (ClamAV) runs.
- **Backups:** need a place away from the server.
- **Health readings:** the rules are for demonstration only. A clinician must set and confirm all limits.
- **Fees:** all amounts are 0 until they are decided.

## Next steps, in order

1. Test the version that will be installed on PostgreSQL, in Docker and in a browser.
2. Make a Paystack test payment from start to end.
3. Decide the fees, the people for each role and the names of the journals.
4. Connect Crossref and a backup store.
5. Install the site fresh, with an empty database.
6. Connect Amazon SES.

## How we work

- One branch for each piece of work. GitHub checks every push: tests on SQLite and PostgreSQL, rules of the project, and security.
- `main` is protected and always green. `dev` follows it.
- Before a push, run the test modules you touched and these checks:

```bash
uv run python scripts/ci_guards.py
uv run python manage.py makemigrations --check --dry-run
uvx ruff check . --isolated --target-version py312 --select E9,F63,F7,F82
```

- Run tests in one process. Do not use `--parallel`.
- Templates have no `<div>`, and no file has long dashes. Write short, plain English.
- Build links with `multition.addresses.main_url` or `publishing.journal_sites.page_url`.
- New public addresses go into the lists in `publishing/tests_roles.py` and `divisions/tests_addresses.py`.
- A model that names a person goes into `security_ops.privacy._sources()`, or into `NOT_IN_THE_COPY` with a reason.
- When you change a default text of a public page, add the old one to `OLD_TEXTS` in `website/public_texts.py`.
- This repository is public. No passwords, keys, `.env` files, server addresses or private data, also not in old commits.
