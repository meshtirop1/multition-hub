# Reading help for reviewers

A peer reviewer can ask Gemini, a program of Google, to read a paper with them. Gemini lists what the paper says it did, points the reviewer may want to check, what a reporting checklist would ask for, and difficult terms. It does not judge the paper. The reviewer writes every word of the review, and an editor decides.

It is off until you switch it on in four places. Nothing goes to Google before all four are on **and** a reviewer presses the button.

## Before you switch it on

1. **Decide that unpublished papers of your authors may go to Google.** The author is asked for each paper, but the choice to offer it is yours.
2. **Use a paid Google project.** Google may use what a free project sends to improve its products, and people may read it. Google itself says not to send confidential text there. With active billing on the project, the paid terms apply ([terms](https://aistudio.google.com/docs/terms)).
3. **Check your own promises.** The privacy policy says that personal data goes only to partners with a written data processing agreement, and that transfers to other countries are protected. Google's paid terms include its Data Processing Addendum. Read it, and have someone who knows the Data Protection Act agree.
4. **Read what the journal tells its reviewers.** COPE and ICMJE treat giving a paper to an AI program as a breach of confidence, unless the journal allows it and the text stays protected. The page Publication ethics gets a paragraph about the reading help by itself, once it is on.

## Switch it on

| Step | Where | What |
| --- | --- | --- |
| 1 | Google AI Studio | Create a key in a project with active billing. New keys only work for the Gemini API. In the settings of the logs, switch logging off for this project |
| 2 | The environment file of the server | `PUBLISHING_READING_HELP_ENABLED=true` and `PUBLISHING_GEMINI_API_KEY=` with the key. Restart the website and the workers. The key belongs only here, never in the admin, an email or a chat |
| 3 | Admin, **External provider configs** | Add or open **Reading help for reviewers (Gemini)**. Address `https://generativelanguage.googleapis.com`, variable `PUBLISHING_GEMINI_API_KEY`. Tick **the key belongs to a paid Google project** only after you have seen the billing, then **Is enabled**. The list should say Connected |
| 4 | Admin, **Journals**, the journal | Tick **reading help from Gemini for reviewers** |

Step 4 needs the right to change the settings of the journal (`publishing.grant_editors`) and a staff account: the editor-in-chief, a publishing administrator and the division manager. Steps 3 and 4 are in the audit log as `publishing.provider.changed` and `publishing.journal.reading_help_changed`.

From then on the submission form of that journal has a box that is not ticked. Papers that were sent earlier have no agreement, so reading help is not available for them. There is no page to ask their authors later.

## When a paper may be sent

All of this must be true. It is asked when the page opens, when the button is pressed, again right before sending, and again before the answer is kept:

- the four switches above are on, and the author of this paper agreed
- the person is the assigned reviewer, accepted the invitation, has not finished the review, and is not an author
- the paper is not decided
- there is a copy without names, and that copy passes the check below
- the limits are not used up

If something is missing, the reviewer reads "Reading help is not available for this paper", without the reason.

## What Google gets

Only the text of the copy without names, and our rules for the answer. No pictures, no paper number, no name of the journal, no reviewer and no address of ours. Google does see the internet address of the server, as every website does.

Google gets the same cleaned copy that a blinded reviewer downloads (`publishing/services/blinding`), never the file as it was uploaded. A copy that cannot be cleaned is not sent.

**The cleaned copy is refused as a whole if it still tells who wrote it.** This second check looks at the text, tables, headers, notes, comments, links, descriptions of pictures and file properties for:

- names of all authors, of the person who sent the paper and of who uploaded it: with and without accents, in capitals, surname alone, initials, and forms such as `jmwangi`
- their email addresses, ORCID iDs, institutions and longer department names
- any email address or ORCID iD at all
- hidden text, or an instruction to a program

A surname or first name that is also an ordinary word, such as Young or Grace, counts only next to another name or initial of the same person. The check also refuses a text with the paper number, the title of the journal or our name.

This means that many papers are refused, and that is on purpose:

- A paper for a double-blind journal gets a cleaned copy when it is uploaded. If the text still names an author somewhere, that copy is refused here. **Ask authors to upload their own copy without names.**
- An author who cites their own earlier work by surname is refused too.
- A single-blind or open journal has no such copy unless the author uploads one. The reviewer there downloads the full file, so page numbers may differ from the places in the answer.

The longest text is 120,000 characters (`PUBLISHING_READING_HELP_MAX_CHARACTERS`), about 40 pages. A longer paper is refused, not cut.

Google says that it does not use paid content to improve its products, and keeps it for a limited time to find misuse ([data retention](https://aistudio.google.com/docs/zdr)). Its usage policies speak of 55 days, and say that its staff may look at a text that its filters flag ([usage policies](https://aistudio.google.com/docs/usage-policies)). We ask in each call that it is not kept in the log of the project (`store: false`, see [logs](https://aistudio.google.com/docs/logs-datasets)). Newer models may keep parts of a text on Google's computers for some hours to answer faster. We cannot call back what Google has received.

## What it costs

A normal paper of 6,000 words is about 9,000 tokens, plus 1,000 for our rules. The answer and the thinking of the model are often 2,000 to 5,000 tokens. With `gemini-3.8-flash` and the prices from 1 January 2027 (1.50 dollars for a million tokens sent, 7.50 for a million received, see [pricing](https://aistudio.google.com/docs/pricing)) that is **about 3 to 6 US cents for one paper**. The most one call can cost is about 20 cents. This is worked out from the price list, not measured.

One answer is kept for each version of a paper, so a second reviewer costs nothing. A call that fails can cost money too.

See the real numbers in the admin under **Use of reading help**: calls and tokens for each journal and month. Only superusers see them, because in a small journal the number would tell an editor that a reviewer asked. The bill itself is in the Google project. Set a budget alert there.

| Setting | Normal value | Meaning |
| --- | --- | --- |
| `PUBLISHING_READING_HELP_PER_DAY` | 5 | Presses of one reviewer in 24 hours |
| `PUBLISHING_READING_HELP_PER_MONTH` | 100 | Calls for one journal in a month |
| `PUBLISHING_READING_HELP_DAYS_KEPT` | 30 | Days until an answer is deleted, if the paper is not decided earlier |
| `PUBLISHING_READING_HELP_MODEL` | `gemini-3.8-flash` | The model. Look at the [list](https://aistudio.google.com/docs/models) and the [end dates](https://aistudio.google.com/docs/deprecations) |
| `PUBLISHING_READING_HELP_TIMEOUT_SECONDS` | 100 | Longest wait for Google. Keep it under 200 |

## Who learns what

| Person | Learns |
| --- | --- |
| Reviewer | The answer they asked for. Never that another reviewer asked: the words are the same, there is no time, and an answer that already exists shows only after 20 to 40 seconds |
| Editor | Only the line "I used the reading help. Every judgement is mine", if the reviewer ticks it. Not the answer, and not whether the author agreed |
| Author | What they chose. Not whether a reviewer used it. The export of their data has the agreement and a fixed sentence that answers are left out |
| Superuser | The audit log: who, which review, model, number of characters, and how it ended. Never the text or the answer |

The tick is the word of the reviewer. We do not check it against the log.

## When the answer is deleted

When the paper is accepted, rejected or withdrawn, when the author takes the agreement back or their data is erased, when the journal switches it off in the admin, and after 30 days. A clean-up every night finds what is left. A backup made in between still has the answer until that backup expires. If one of these things happens while Gemini is reading, the answer is thrown away.

## Switch it off

- One journal: remove the tick in the journal. Its stored answers are deleted at once.
- Everywhere, now: remove **Is enabled** in the provider row. No restart is needed.
- For good: `PUBLISHING_READING_HELP_ENABLED=false`, restart, and delete the key in Google AI Studio. The texts on the public pages go away too.

If the key leaks, delete it in Google AI Studio first.

## What it cannot do

- **It can be wrong.** It can miss a mistake, or see one that is not there.
- **The search for names is not complete.** It does not find a nickname, a misspelled name, a name inside a picture, or a sentence such as "in our clinic in Karatina". It does not look at cities, countries or phone numbers.
- **A clever paper may still influence the answer.** The paper is marked as data, the rules stand apart, and known tricks are refused. In a PDF we cannot see hidden text, such as white letters.
- **The search for judgements is not complete.** We drop points with words of praise, blame, a score, advice or a link. Some judgements get through, and some harmless points are dropped.
- The time until an answer shows is not a perfect secret: an answer that is new can take longer than 40 seconds.

## For developers

| Part | File |
| --- | --- |
| Rules, limits, the call in a worker, deletion | `publishing/services/reading_help.py` |
| Text of the copy, search for names | `publishing/services/reading_text.py` |
| Request and connection | `publishing/services/gemini.py` |
| What of an answer may be shown | `publishing/services/reading_answer.py` |
| Tests, with a fake Google | `publishing/tests_reading_help.py` |

The client follows these pages of Google, read on 25 December 2026. The old addresses under ai.google.dev lead there.

- [generateContent](https://aistudio.google.com/api-reference/generate-content): address, reasons why an answer ends, counted tokens, safety categories. Google recommends its newer Interactions API for new work, and says that generateContent "remains fully supported" ([migration](https://aistudio.google.com/docs/migrate-to-interactions)). We use generateContent, because the newer one keeps conversations unless told otherwise.
- [API keys](https://aistudio.google.com/docs/api-key): the header `x-goog-api-key`.
- [Structured output](https://aistudio.google.com/docs/structured-output): the parts of a JSON schema that Google follows. It does not follow a greatest length, so we cut ourselves.
- [Safety settings](https://aistudio.google.com/docs/safety-settings).

The reference does not show where `store`, `systemInstruction` and `responseJsonSchema` stand in the request. Their places come from Google's own [Python library](https://github.com/googleapis/python-genai/blob/main/google/genai/models.py). **No real call was made while this was built**, so make one with an invented paper before you offer it to a journal.
