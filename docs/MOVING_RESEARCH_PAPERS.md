# Moving old research papers into a journal

Which desk does what, and the order of a release: [PAPER_DESKS.md](PAPER_DESKS.md).

New papers go to the journals. Papers sent to the research desk before that finish their review there. Once such a
paper is published, it can move into a journal. A person does this by hand with two commands. Neither runs by itself.

## Before you start

1. Choose the journal, the volume and the issue. The commands have no default. The journal needs a public page.
   For a journal that shall only keep old articles, switch off "Takes new papers" in the admin. Do not switch off
   "Is active": that hides the journal and its articles, also at the old addresses of the papers.
2. Count what is there. This prints numbers only: `python manage.py check_research_move`
3. Make a backup of the database.

## Look first, then move

```
python manage.py move_research_papers --journal CODE --volume 1 --issue 1 --exclude MS-2026-001
```

Without `--apply` nothing changes. The command names every paper that can move, and the reason for every paper that
stays. `MS-2026-001` is the sample paper of the seed data, so exclude it. Write `--exclude none` if there is nothing to exclude.

The research desk kept the authors as one text. A journal needs the name, affiliation, city, country and address of each
one. A person reads the text and writes them into a CSV file, in the order of the paper:

```
paper,name,department,affiliation,city,country,email,orcid
```

The first run prints lines to start this file with. Add it with `--authors authors.csv`. The command refuses names that are
not in the old text and says when an address or an ORCID iD is missing. It also lists what the file adds to the old record,
such as a city. Ask the authors for these facts. Do not guess them, and keep the file off shared folders.

| Option | Use |
|---|---|
| `--paper CODE` | Look at this paper only. Repeat it for more. |
| `--registered-doi CODE` | You opened the DOI of this paper at doi.org and it is registered. |
| `--by ADDRESS` | The account of the person who moves the papers. It goes into the audit log. |
| `--apply` | Move the papers. |

Each paper moves completely or not at all. A second run skips the papers that have moved.

## What stays on the research desk

- papers that are not published, with their fees and reviews, and rejected papers
- papers whose last decision is not an acceptance, or that somebody reviewed or decided who may be an author
- papers with fewer reviews than the journal asks for, or with another kind of review or another licence
- papers without a date of publication, a link to a PDF or a readable author list
- papers with a withdrawal notice, which journals do not have
- papers with a real DOI that nobody has confirmed

## What changes

- The article gets the texts, dates, finished reviews, decisions and notices of the old record. A DOI that was made up
  (10.5555) is left behind. The old code becomes the article number, and there is no page range.
- Nobody gets a mail and no fee is started. Old payments stay in the old ledger.
- The old addresses of the paper, its two citations and its API entry lead to the article for good (301). The private
  payment link of the author stays as it is.
- The old record is kept unchanged. On the research desk it can be read, but not changed. Corrections and retractions
  are made in the journal. The PDF stays the one the old record links to.
- These parts stay in the old record only: requests for a revision, the score for reproducibility, the field, and the
  six checks. The article page says how many checks the paper passed.

## The way back

```
python manage.py undo_research_move --paper MS-2026-002
python manage.py undo_research_move --paper MS-2026-002 --by ADDRESS --apply
```

This removes the copies, and the old addresses show the old page again. Browsers may lead to the article for up to an
hour longer. It works only while nothing about the paper has changed in the journal: no notice, no edit, no
notification. Reading and downloading do not count. An update of the software that adds a field to these tables counts as
a change too. If the command refuses, only the backup from before the move brings the paper back.
Undo all moves before you reverse the migration `publishing 0016`.
