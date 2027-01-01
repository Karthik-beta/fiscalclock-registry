"""Trial: can a self-hosted Firecrawl find the report links that an agent finds? Writes leads.json."""

import json
import re
import urllib.parse
import urllib.request
import urllib.robotparser

API = "http://localhost:3002/v2"
REPORT = re.compile(r"(annual|integrated)[\W_]*(integrated[\W_]*)?(report|review)|memoria|relat[oó]rio[\W_]*anual|20-?F", re.I)
PAGE = re.compile(r"report|investor|financial|inversor|memoria", re.I)
COMPANIES = """KE|Safaricom|https://www.safaricom.co.ke
ZA|MTN Group|https://www.mtn.com
ZA|Shoprite Holdings|https://www.shopriteholdings.co.za
ZA|Sasol|https://www.sasol.com
ZA|Standard Bank Group|https://www.standardbank.com
KE|Equity Group Holdings|https://equitygroupholdings.com
MA|Maroc Telecom|https://www.iam.ma
NG|Zenith Bank|https://www.zenithbank.com
ZA|Nampak|https://www.nampak.com
NG|Seplat Energy|https://www.seplatenergy.com
BR|Petrobras|https://www.investidorpetrobras.com.br
CO|Ecopetrol|https://www.ecopetrol.com.co
CL|Falabella|https://investors.falabella.com
CL|Cencosud|https://www.cencosud.com
AR|YPF|https://inversores.ypf.com
PE|Credicorp|https://credicorp.gcs-web.com
BR|Suzano|https://ri.suzano.com.br
BR|WEG|https://ri.weg.net
CL|Enel Americas|https://www.enelamericas.com
CL|Empresas Copec|https://investor.empresascopec.cl"""


def allowed(url):
    robots = urllib.robotparser.RobotFileParser(urllib.parse.urljoin(url, "/robots.txt"))
    try:
        robots.read()
    except Exception:
        return False
    return robots.can_fetch("*", url)


def post(path, body):
    request = urllib.request.Request(API + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=150) as r:
        return json.load(r)


def links(answer):
    found = answer.get("links") or (answer.get("data") or {}).get("links") or []
    return [(one, "") if isinstance(one, str) else (one["url"], one.get("title") or "") for one in found]


def reports(found):
    """{year: (url, title)} of the links that look like an annual report in a PDF."""
    years = {}
    for url, title in found:
        text = urllib.parse.unquote(url.rsplit("/", 1)[-1]) + " " + title
        if url.startswith("https://") and ".pdf" in url.lower() and REPORT.search(text):
            for year in re.findall(r"(?<!\d)20[12]\d(?!\d)", text)[:1]:
                years.setdefault(int(year), (url, title))
    return years


def find(site):
    if not allowed(site):
        return {}, "robots.txt or no answer"
    found = links(post("/map", {"url": site, "search": "annual report", "limit": 500}))
    years = reports(found)
    pages = [url for url, title in found if ".pdf" not in url.lower() and PAGE.search(url + title)]
    for page in sorted(pages, key=lambda url: ("annual" not in url.lower(), len(url)))[:4]:
        if len(years) >= 2:
            break
        if allowed(page):
            try:
                years = {**reports(links(post("/scrape", {"url": page, "formats": ["links"]}))), **years}
            except Exception as problem:
                print(f"  {page}: {problem}")
    return years, f"{len(found)} links mapped"


leads = []
for line in COMPANIES.splitlines():
    country, name, site = line.split("|")
    try:
        years, note = find(site)
    except Exception as problem:
        years, note = {}, str(problem)
    pairs = [(a, b) for a in sorted(years, reverse=True) for b in (a - 1, a - 2) if b in years]
    print(f"| {name} | {country} | {sorted(years)[-4:]} | {'lead' if pairs else 'no pair'} | {note[:60]} |", flush=True)
    if pairs:
        leads.append({"country": country, "name": name, "reports": [{"title": years[y][1] or f"Annual report {y}", "url": years[y][0]} for y in pairs[0]]})
json.dump(leads, open("leads.json", "w"), indent=1)
print(f"{len(leads)} leads from {len(COMPANIES.splitlines())} companies")
