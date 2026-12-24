"""
Seed data for the ETF catalogue: exchange venues and issuer brands.

Both are **derived from the source data and then resolved by hand**, which is why they
are data rather than a query. Neither can be reconstructed from the `financedatabase`
columns alone: the package gives a short venue code and an operating MIC, and nothing
that says which country or region a venue is in; and it gives the issuer as the issuer
spells itself, which is frequently not the name anyone searches for.

EXCHANGES — 63 venues, covering all 32,270 ETF rows, 6,894 of them US-listed.

This replaces `exchange_metadata.py`, which held 50 entries against the 63 codes the data
uses and was wrong in ways that mattered:

- **15 codes missing entirely**, leaving 1,481 funds with no country at all.
- **`BTS` labelled Slovakia.** It is Cboe BZX, **US** — 1,814 funds, including ARKK.
- **`NGM` labelled Sweden.** It is Nasdaq Global Market, **US** — 1,206 funds, including
  QQQ and TLT.
- `location` was free text rather than a code; one value was `'UK / Europe'`, which is
  neither a country nor filterable.

Those two mislabels alone filed 3,020 US funds offshore, which is why the US universe
read 3,874 instead of 6,894.

Europe is one region by explicit decision — the owner accepted lumping it rather than
carrying a country hierarchy for a facet nobody filters that finely.

**The MIC cannot substitute for the code.** Five of these are operating MICs covering
several venues: `XNAS` spans Nasdaq's three tiers (`NGM`, `NMS`, `NCM`), `OTCM` spans the
OTC tiers, `XJPX` covers TSE, and `XKRX`/`XMAD` likewise. So venue names for those come
from the exchange code, not the MIC, and `mic` is carried for display and cross-reference
only.

Four region calls are judgment rather than data, recorded so they can be revisited:
`IST` (Turkey) and `MCX` (Russia) are filed Europe; `TLV` (Israel, 90 funds) is filed
Asia on geography although MSCI and FTSE group Israel with developed Europe; `SAU` and
`DOH` are filed Asia because the region vocabulary has no Middle East. Also worth knowing:
all 18 `MCX` funds are RUB-denominated and effectively untradeable since 2022.

FAMILY_BRANDS — 14 aliases out of 637 families.

Only where the brand differs from the family name. `iShares` appears **zero times** in the
`family` column and in thousands of fund names, so `family = 'iShares'` matches nothing
without this.

**Deliberately not auto-derived.** The obvious rule — dominant leading token of a family's
fund names at a 70% floor — gets the two critical cases right and then mangles others:
`Global X Funds` becomes `Global` at 92%, `First Trust Advisors` becomes `First` at 73%.
A wrong alias resolves a filter to the wrong issuer silently, which is worse than a
`no_match` that lists candidates.

Two measured notes on families that need **no** alias, against the plan's claims:

- **UBS**: the plan reported a 61% leading-token score. That is a whitespace artefact —
  407 names begin `UBS(Lux)Fund...` with no space, so the splitter reads a different
  token. `UBS` is in 98.7% of its names and needs nothing.
- **JPMorgan**: genuinely fails the floor at 57.8%, because 41% of its names abbreviate to
  `JPM`. It still needs no alias, since `JPMorgan` is the family value's leading word and
  is what a user types.

Confirmed as already their own brand: Xtrackers 97.0%, Invesco 98.8%, Amundi 98.3%,
WisdomTree 99.1%, Vanguard 98.0%, BNP Paribas 90.2%.
"""

from __future__ import annotations

#: Exchange code -> venue. Ordered by fund count, which is the order that makes the file
#: readable rather than any order the loader needs.
EXCHANGES: dict[str, dict[str, str]] = {
    'GER': {"mic": 'XETR', "name": 'Xetra', "country": 'DE', "region": 'Europe'},   # 3,731
    'PCX': {"mic": 'ARCX', "name": 'NYSE Arca', "country": 'US', "region": 'US'},   # 3,269
    'LSE': {"mic": 'XLON', "name": 'London Stock Exchange', "country": 'GB', "region": 'Europe'},   # 2,975
    'EBS': {"mic": 'XSWX', "name": 'SIX Swiss Exchange', "country": 'CH', "region": 'Europe'},   # 2,662
    'TOR': {"mic": 'XTSE', "name": 'Toronto Stock Exchange', "country": 'CA', "region": 'Americas'},   # 1,913
    'BTS': {"mic": 'BATS', "name": 'Cboe BZX Exchange', "country": 'US', "region": 'US'},   # 1,814
    'BER': {"mic": 'XBER', "name": 'Börse Berlin', "country": 'DE', "region": 'Europe'},   # 1,699
    'DUS': {"mic": 'XDUS', "name": 'Börse Düsseldorf', "country": 'DE', "region": 'Europe'},   # 1,673
    'FRA': {"mic": 'XFRA', "name": 'Börse Frankfurt', "country": 'DE', "region": 'Europe'},   # 1,599
    'MIL': {"mic": 'XMIL', "name": 'Euronext Milan (Borsa Italiana)', "country": 'IT', "region": 'Europe'},   # 1,491
    'MUN': {"mic": 'XMUN', "name": 'Börse München', "country": 'DE', "region": 'Europe'},   # 1,419
    'NGM': {"mic": 'XNAS', "name": 'Nasdaq Global Market', "country": 'US', "region": 'US'},   # 1,206
    'PAR': {"mic": 'XPAR', "name": 'Euronext Paris', "country": 'FR', "region": 'Europe'},   # 944
    'MEX': {"mic": 'XMEX', "name": 'Bolsa Mexicana de Valores', "country": 'MX', "region": 'Americas'},   # 728
    'AMS': {"mic": 'XAMS', "name": 'Euronext Amsterdam', "country": 'NL', "region": 'Europe'},   # 664
    'HAM': {"mic": 'XHAM', "name": 'Börse Hamburg', "country": 'DE', "region": 'Europe'},   # 535
    'JPX': {"mic": 'XJPX', "name": 'Japan Exchange Group (Tokyo Stock Exchange)', "country": 'JP', "region": 'Asia'},   # 492
    'KSC': {"mic": 'XKRX', "name": 'Korea Exchange', "country": 'KR', "region": 'Asia'},   # 415
    'NSE': {"mic": 'XNSE', "name": 'National Stock Exchange of India', "country": 'IN', "region": 'Asia'},   # 387
    'PNK': {"mic": 'OTCM', "name": 'OTC Markets (Pink)', "country": 'US', "region": 'US'},   # 270
    'HKG': {"mic": 'XHKG', "name": 'Hong Kong Stock Exchange', "country": 'HK', "region": 'Asia'},   # 249
    'NMS': {"mic": 'XNAS', "name": 'Nasdaq Global Select Market', "country": 'US', "region": 'US'},   # 239
    'ASX': {"mic": 'XASX', "name": 'Australian Securities Exchange', "country": 'AU', "region": 'Oceania'},   # 225
    'SHZ': {"mic": 'XSHE', "name": 'Shenzhen Stock Exchange', "country": 'CN', "region": 'Asia'},   # 166
    'CPH': {"mic": 'XCSE', "name": 'Nasdaq Copenhagen', "country": 'DK', "region": 'Europe'},   # 132
    'VIE': {"mic": 'XWBO', "name": 'Wiener Börse (Vienna Stock Exchange)', "country": 'AT', "region": 'Europe'},   # 116
    'STU': {"mic": 'XSTU', "name": 'Börse Stuttgart', "country": 'DE', "region": 'Europe'},   # 115
    'NEO': {"mic": 'NEOE', "name": 'Cboe Canada (NEO Exchange)', "country": 'CA', "region": 'Americas'},   # 110
    'BSE': {"mic": 'XBOM', "name": 'BSE (Bombay Stock Exchange)', "country": 'IN', "region": 'Asia'},   # 104
    'SGO': {"mic": 'XSGO', "name": 'Santiago Stock Exchange', "country": 'CL', "region": 'Americas'},   # 102
    'NYQ': {"mic": 'XNYS', "name": 'New York Stock Exchange', "country": 'US', "region": 'US'},   # 94
    'SHH': {"mic": 'XSHG', "name": 'Shanghai Stock Exchange', "country": 'CN', "region": 'Asia'},   # 91
    'TLV': {"mic": 'XTAE', "name": 'Tel Aviv Stock Exchange', "country": 'IL', "region": 'Asia'},   # 90
    'JNB': {"mic": 'XJSE', "name": 'Johannesburg Stock Exchange', "country": 'ZA', "region": 'Africa'},   # 89
    'AQS': {"mic": 'AQXE', "name": 'Aquis Exchange', "country": 'GB', "region": 'Europe'},   # 63
    'SAO': {"mic": 'BVMF', "name": 'B3 (Brasil Bolsa Balcão)', "country": 'BR', "region": 'Americas'},   # 60
    'TAI': {"mic": 'XTAI', "name": 'Taiwan Stock Exchange', "country": 'TW', "region": 'Asia'},   # 50
    'JKT': {"mic": 'XIDX', "name": 'Indonesia Stock Exchange', "country": 'ID', "region": 'Asia'},   # 45
    'SES': {"mic": 'XSES', "name": 'Singapore Exchange', "country": 'SG', "region": 'Asia'},   # 45
    'NZE': {"mic": 'XNZE', "name": 'NZX (New Zealand Exchange)', "country": 'NZ', "region": 'Oceania'},   # 39
    'MCX': {"mic": 'MISX', "name": 'Moscow Exchange', "country": 'RU', "region": 'Europe'},   # 18
    'KLS': {"mic": 'XKLS', "name": 'Bursa Malaysia', "country": 'MY', "region": 'Asia'},   # 14
    'IST': {"mic": 'XIST', "name": 'Borsa Istanbul', "country": 'TR', "region": 'Europe'},   # 13
    'SET': {"mic": 'XBKK', "name": 'Stock Exchange of Thailand', "country": 'TH', "region": 'Asia'},   # 13
    'WSE': {"mic": 'XWAR', "name": 'Warsaw Stock Exchange (GPW)', "country": 'PL', "region": 'Europe'},   # 12
    'STO': {"mic": 'XSTO', "name": 'Nasdaq Stockholm', "country": 'SE', "region": 'Europe'},   # 11
    'BUD': {"mic": 'XBUD', "name": 'Budapest Stock Exchange', "country": 'HU', "region": 'Europe'},   # 10
    'LIS': {"mic": 'XLIS', "name": 'Euronext Lisbon', "country": 'PT', "region": 'Europe'},   # 10
    'OSL': {"mic": 'XOSL', "name": 'Euronext Oslo Børs', "country": 'NO', "region": 'Europe'},   # 9
    'SAU': {"mic": 'XSAU', "name": 'Saudi Exchange (Tadawul)', "country": 'SA', "region": 'Asia'},   # 8
    'IOB': {"mic": 'XLON', "name": 'London Stock Exchange International Order Book', "country": 'GB', "region": 'Europe'},   # 7
    'MCE': {"mic": 'XMAD', "name": 'Bolsa de Madrid (BME)', "country": 'ES', "region": 'Europe'},   # 5
    'TWO': {"mic": 'ROCO', "name": 'Taipei Exchange (TPEx)', "country": 'TW', "region": 'Asia'},   # 4
    'HAN': {"mic": 'XHAN', "name": 'Börse Hannover', "country": 'DE', "region": 'Europe'},   # 3
    'LIT': {"mic": 'XLIT', "name": 'Nasdaq Vilnius', "country": 'LT', "region": 'Europe'},   # 3
    'ATH': {"mic": 'ASEX', "name": 'Athens Stock Exchange', "country": 'GR', "region": 'Europe'},   # 2
    'BRU': {"mic": 'XBRU', "name": 'Euronext Brussels', "country": 'BE', "region": 'Europe'},   # 2
    'DOH': {"mic": 'DSMD', "name": 'Qatar Stock Exchange', "country": 'QA', "region": 'Asia'},   # 2
    'NCM': {"mic": 'XNAS', "name": 'Nasdaq Capital Market', "country": 'US', "region": 'US'},   # 2
    'HEL': {"mic": 'XHEL', "name": 'Nasdaq Helsinki', "country": 'FI', "region": 'Europe'},   # 1
    'ICE': {"mic": 'XICE', "name": 'Nasdaq Iceland', "country": 'IS', "region": 'Europe'},   # 1
    'ISE': {"mic": 'XDUB', "name": 'Euronext Dublin', "country": 'IE', "region": 'Europe'},   # 1
    'PRA': {"mic": 'XPRA', "name": 'Prague Stock Exchange', "country": 'CZ', "region": 'Europe'},   # 1
}

#: `family` as stored -> the brand a user types. Hand-seeded; see the module docstring.
FAMILY_BRANDS: dict[str, str] = {
    'BlackRock Asset Management': 'iShares',   # 5,133 funds
    'Lyxor International Asset Management': 'Lyxor',   # 2,078 funds
    'State Street Global Advisors': 'SPDR',   # 1,171 funds
    'Global X Funds': 'Global X',   # 619 funds
    'First Trust Advisors': 'First Trust',   # 584 funds
    'LGIM Managers': 'L&G',   # 394 funds
    'DWS Investment': 'Xtrackers',   # 285 funds
    'Mirae Asset Global Investments': 'TIGER',   # 131 funds
    'Nomura Asset Management': 'NEXT FUNDS',   # 119 funds
    'Samsung Asset Management': 'KODEX',   # 91 funds
    'Barclays': 'iPath',   # 58 funds
    'Nikko Asset Management': 'Listed Index Fund',   # 51 funds
    'Mitsubishi Asset Management': 'MAXIS',   # 32 funds
    'FT Portfolios': 'First Trust',   # 31 funds
}
