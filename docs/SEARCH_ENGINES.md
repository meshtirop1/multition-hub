# Search engines and article indexes

What the site does by itself, what somebody has to do once, and what no code can do.

## What the site does

| For | What it gets |
| --- | --- |
| Google, Bing and others | One address per page, a title that fits a page of results, a description of its own, structured data (article, journal, author, job, news) and a sitemap with dates |
| Google Scholar | `citation_*` tags with title, authors, journal, issue, DOI and PDF, the abstract without signing in, and lists of articles by date that lead to every article |
| Readers and search engines | The full text of an article on its own page, not only in the PDF |
| Bing, Yandex, Seznam and Naver | A message (IndexNow) at the moment an article, news item or internship is published or changed. Google does not take part |
| Library services and reading apps | A feed for each journal at `feed.xml`, OAI-PMH at `/publishing/oai/` with the formats `oai_dc` and `jats`, and every article as JATS XML (`article.xml`) |

- The full text comes from the record that the PDF is made from. A journal with the model "Subscription", or a file that
  could not be split into sections, shows only the abstract.
- The pictures of an article are drawn again from the Word file when its PDF is made, without hidden details such as
  the place of a photo. Articles from before this get theirs with `python manage.py article_pictures`.
- A withdrawn article keeps its page. Its title starts with "Retracted:" everywhere outside the site.
- The DOI is shown to search engines only after Crossref confirmed it.
- Private pages (portals, workspace, API, uploads) are closed to search engines in two ways: `robots.txt` and a header.
- Pages with a search or a filter are not indexed. The plain pages of a long list are.

## Once, after the site is live

1. **Google Search Console** (search.google.com/search-console): add a *domain property* for `multition.com` and prove it
   with the DNS record Google shows. That covers every journal address too. Then send in `https://multition.com/sitemap.xml`
   and the sitemap of each journal that has its own address.
2. **Bing Webmaster Tools** (bing.com/webmasters): import the site from Search Console, or prove it with
   `BING_SITE_VERIFICATION`. Bing also serves DuckDuckGo, Yahoo and Copilot.
3. **IndexNow**: put 32 random letters and numbers in `INDEXNOW_KEY`, make sure `SITE_BASE_URL` starts with `https://`, and
   restart the web and the Celery service. The key is public by design: it can be read at `https://multition.com/<key>.txt`.
4. **Google Scholar** finds the articles by itself within some weeks. Later, check with `site:multition.com` on
   scholar.google.com. If nothing shows, use its inclusion request form.
5. Check one article with Google's Rich Results Test and the front page with PageSpeed Insights.

If somebody cannot use DNS, `GOOGLE_SITE_VERIFICATION`, `BING_SITE_VERIFICATION` and `YANDEX_SITE_VERIFICATION` put the code
in the head of every public page.

## What the editors do

- Give every article a title that says what was found or studied, an abstract of 150 to 250 words and four to six keywords
  that people really search for.
- Publish on a regular schedule and keep old addresses. Never change the address of a published article.
- Get an ISSN for each journal and enter it in the admin. Turn on Crossref, so that every article has a DOI.
- Ask authors to link the article from their university page, ORCID and ResearchGate. Links from real institutions count
  more than anything on the page itself.
- Remove sample journals, papers and people before the site goes live. Repeated or invented text hurts the whole site.

## What no code can do

No setting puts a journal at the top. Position depends on good papers, links and time. DOAJ, Scopus, Web of Science and
PubMed Central choose journals themselves. PubMed Central
asks for JATS XML: check a few articles with its style checker before you apply. Pictures are not in the XML yet. Never buy links, citations or a place in an "impact factor" list: search engines
and indexes remove journals for it.
