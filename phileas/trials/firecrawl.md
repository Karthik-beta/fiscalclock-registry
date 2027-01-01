# Trial: Firecrawl Local for finding report links (1 January 2027)

**Result: 20 companies gave 2 leads and 0 entries.** It is not a replacement for an agent's search as tried here.

The trial ran `firecrawl-local` 0.1.1 in CI with `FIRECRAWL_CLOUD=off`, which keeps search and blocked pages away from Firecrawl's cloud. For 10 African and 10 South American companies, a script was given the home page or investor site, mapped it (up to 500 links), scraped up to 4 pages that looked like report pages, and paired PDF links whose name looked like an annual report. The leads then went through the pipeline in the runner. Nothing was pushed.

| Outcome | Companies |
| --- | --- |
| A lead | Safaricom, Enel Americas |
| Lead refused by the site (HTTP 403) | Safaricom |
| Lead left out: no sentence dates a year end | Enel Americas |
| Map returned only the home page | Equity Group, Maroc Telecom, Zenith Bank, Nampak, Seplat Energy, Falabella |
| Links mapped, but no pair of report PDFs found | the other 12 |

For comparison, an earlier batch of 24 leads from an AI agent with web search gave 17 entries. The companies differ, so this is not a strict comparison.

## Limits

- One run. The link picker was simple, and the script was not given report pages, so a better script might do better.
- The first release of Firecrawl's server did not build from source in CI, so the server was not tried.
- Search is not part of the local version; it goes to Firecrawl Cloud.
