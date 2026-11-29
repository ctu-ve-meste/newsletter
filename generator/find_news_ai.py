#!/usr/bin/env python3
"""Najde přes Claude API s webovým vyhledáváním knižní události z poslední doby a uloží je
do novinky_ai.json. generate.py je pak přidá mezi kandidáty (typ "novinka", případně "umrti").

Pravidla: jen knihy, literatura, čtení, knihovny, nakladatelství; nic politického ani sporného.
Nejdřív česká a slovenská scéna, ze světa jen opravdu velké věci. Kandidát bez zdroje, který
model skutečně našel při vyhledávání, se zahodí. Nic se do newsletteru nedostane bez lidského
výběru ve schvalovací stránce.

Bez ANTHROPIC_API_KEY skončí bez chyby. Model: NEWS_MODEL (výchozí claude-sonnet-5-5).
Typ nástroje pro vyhledávání: WEB_SEARCH_TOOL (výchozí web_search_20250305).
"""
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "novinky_ai.json"
MODEL = os.environ.get("NEWS_MODEL") or "claude-sonnet-5-5"
TOOL = os.environ.get("WEB_SEARCH_TOOL") or "web_search_20250305"
MAX_USES = int(os.environ.get("NEWS_MAX_SEARCHES") or 10)
DAYS = 30
MAX_CANDS = 12

SYSTEM = """Jsi redaktor měsíčního newsletteru čtenářského festivalu Čtu ve městě. Hledáš na webu podněty z knižního světa pro další číslo.

CO HLEDAT (jen knihy, literatura, čtení, knihovny, nakladatelství, literární ceny a festivaly):
- jen CELOSTÁTNÍ (české nebo slovenské) a mezinárodní věci: celostátní literární ceny a nominace (Státní cena za literaturu, Magnesia Litera, Anasoft litera apod.), zajímavé nové knihy a překlady, zprávy z knižního trhu a nakladatelství s dosahem přes celou zemi, velké knižní akce,
- ze světa jen opravdu velké věci: významné literární ceny (kromě Nobelovy ceny, tu řeší jiný krok), velké knižní novinky známých autorů,
- úmrtí významných spisovatelů a překladatelů z poslední doby (typ "umrti"), důstojně a věcně; jako zdroj dej přednost zpravodajským a oborovým webům, ne Wikipedii.

CO NE: místní a regionální věci (akce jedné knihovny, města nebo kraje, jarmarky, besedy, autorská čtení, místní soutěže), politika, politické postoje autorů, skandály, soudní spory, kontroverze, soukromé okolnosti, drby, reklama na jednotlivé obchody, události mimo knižní svět.

PRAVIDLA:
- Používej jen to, co jsi našel ve zdrojích při vyhledávání. Nic nedoplňuj z paměti a nic nevymýšlej.
- Každý kandidát musí mít odkaz na stránku, kterou jsi při vyhledávání skutečně našel.
- Zajímají nás události z posledních {days} dní (dnes je {today}) a oznámené události, které přijdou v nejbližších týdnech.
- Piš česky, věcně, vlastními slovy; žádné citáty ze zdrojů.
- Vrať nejvýše {n} kandidátů, od nejzajímavějšího.

Vrať POUZE JSON: {{"kandidati": [{{"typ": "novinka" nebo "umrti", "jmeno": "autor, kniha nebo cena", "popis": "krátké upřesnění (např. český spisovatel)", "udalost": "jedna věcná věta, co se stalo, nejvýše 200 znaků", "datum": "datum události česky, např. 12. listopadu, nebo prázdné", "odkaz": "https://...", "zdroj": "název webu"}}]}}"""


def warn(msg):
    print(f"::warning::{msg}")


def call_claude(system, user):
    """Jedno zadání s vyhledáváním. Vrací (text, množina odkazů, které model při vyhledávání našel)."""
    messages = [{"role": "user", "content": user}]
    found, text = set(), ""
    for _ in range(4):  # pause_turn: model chce pokračovat v dlouhém hledání
        body = json.dumps({"model": MODEL, "max_tokens": 6000, "system": system, "messages": messages,
                           "tools": [{"type": TOOL, "name": "web_search", "max_uses": MAX_USES}]}).encode()
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=body,
            headers={"Content-Type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                     "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=300) as r:
            res = json.load(r)
        for b in res.get("content", []):
            if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
                found.update(x["url"] for x in b["content"] if isinstance(x, dict) and x.get("url"))
            if b.get("type") == "text":
                text = b.get("text", "") if not text else text + b.get("text", "")
                for c in b.get("citations") or []:
                    if c.get("url"):
                        found.add(c["url"])
        if res.get("stop_reason") != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": res["content"]}]
        text = ""
    return text, found


def norm(url):
    return re.sub(r"^https?://(www\.)?", "", url.strip()).rstrip("/").split("#")[0].lower()


def parse(raw):
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", raw, flags=re.S)
    return json.loads(m.group(0) if m else raw)["kandidati"]


def clean(cands, found):
    seen, out, dropped = set(), [], []
    ok = {norm(u) for u in found}
    for c in cands:
        url = str(c.get("odkaz", "")).strip()
        udalost = str(c.get("udalost", "")).strip()
        if not url.startswith(("http://", "https://")) or not udalost:
            dropped.append(f"{c.get('jmeno', '?')} (chybí odkaz nebo popis)")
            continue
        if ok and norm(url) not in ok:
            dropped.append(f"{c.get('jmeno', '?')} (odkaz model při hledání nenašel)")
            continue
        if norm(url) in seen:
            continue
        seen.add(norm(url))
        out.append({
            "id": "ai-" + hashlib.md5(url.encode()).hexdigest()[:8],
            "typ": "umrti" if c.get("typ") == "umrti" else "novinka",
            "jmeno": str(c.get("jmeno", "")).strip(), "popis": str(c.get("popis", "")).strip(),
            "udalost": udalost[:240], "datum": str(c.get("datum", "")).strip(), "score": 20,
            "zdroj": str(c.get("zdroj", "")).strip() or "web (AI)", "odkaz": url, "ai": True})
    return out[:MAX_CANDS], dropped


def write(cands):
    OUT.write_text(json.dumps({"vygenerovano": datetime.date.today().isoformat(), "kandidati": cands},
                              ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY není nastaven, knižní události se nehledají.")
        return 0
    today = datetime.date.today()
    system = SYSTEM.format(days=DAYS, today=today.isoformat(), n=MAX_CANDS)
    user = ("Najdi podněty pro newsletter. Měsíc, pro který se číslo připravuje, je příští kalendářní měsíc. "
            "Hledej česky a slovensky, u světových událostí i anglicky.")
    dropped = []
    try:
        raw, found = call_claude(system, user)
        cands, dropped = clean(parse(raw), found)
    except Exception as e:  # nic nesmí shodit generování návrhu
        warn(f"Hledání knižních událostí selhalo, pokračuje se bez nich: {e}")
        write([])
        return 0
    write(cands)
    print(f"Knižní události: {len(cands)} kandidátů, zahozeno {len(dropped)}")
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write(f"## Knižní události z webu ({MODEL})\n\n")
            for c in cands:
                f.write(f"- **{c['jmeno'] or c['typ']}**: {c['udalost']} ([{c['zdroj']}]({c['odkaz']}))\n")
            if dropped:
                f.write("\nZahozeno:\n" + "\n".join(f"- {d}" for d in dropped) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
