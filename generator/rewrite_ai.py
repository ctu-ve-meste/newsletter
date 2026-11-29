#!/usr/bin/env python3
"""Přepíše texty položek ze světa knih (polozky.json) do polozky_claude.json přes Claude API.

Nahrazuje scheduled task z generator/ai_task.md: stejná pravidla, ale běží v GitHub Action
a čerpá z API klíče (ANTHROPIC_API_KEY), ne z limitů plánu.
Bez klíče skončí bez chyby a nic nezapíše. Selhání jedné položky nechá původní text.
Model lze přepsat proměnnou REWRITE_MODEL (výchozí claude-sonnet-5-5).
"""
import datetime
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL = os.environ.get("REWRITE_MODEL") or "claude-sonnet-5-5"
WARN = []


def warn(msg):
    WARN.append(msg)
    print(f"::warning::{msg}")


def rules():
    """Pravidla psaní se berou přímo z ai_task.md, ať jsou na jednom místě."""
    md = (ROOT / "generator" / "ai_task.md").read_text(encoding="utf-8")
    m = re.search(r"## Pravidla psaní\s*(.*)", md, flags=re.S)
    return (m.group(1) if m else md).strip()


WEB = os.environ.get("REWRITE_WEB", "1") != "0"          # REWRITE_WEB=0 vypne ověřování na webu
TOOL = os.environ.get("WEB_SEARCH_TOOL") or "web_search_20250305"


def call_claude(system, user, web=False):
    """Vrací (text, množina odkazů, které model při vyhledávání skutečně našel)."""
    messages = [{"role": "user", "content": user}]
    found, text = set(), ""
    for _ in range(4):  # pause_turn: model chce pokračovat v hledání
        payload = {"model": MODEL, "max_tokens": 3000, "system": system, "messages": messages}
        if web:
            payload["tools"] = [{"type": TOOL, "name": "web_search", "max_uses": 3}]
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                     "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=240) as r:
            res = json.load(r)
        for blk in res.get("content", []):
            if blk.get("type") == "web_search_tool_result" and isinstance(blk.get("content"), list):
                found.update(x["url"] for x in blk["content"] if isinstance(x, dict) and x.get("url"))
            if blk.get("type") == "text":
                text += blk.get("text", "")
                found.update(c["url"] for c in blk.get("citations") or [] if c.get("url"))
        if res.get("stop_reason") != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": res["content"]}]
        text = ""
    return text, found


def norm(url):
    return re.sub(r"^https?://(www\.)?", "", str(url).strip()).rstrip("/").split("#")[0].lower()


WEEKDAYS = re.compile(r"\b(pondělí|úterý|úterk\w*|středa|středu|středy|čtvrtek|čtvrtk\w*|pátek|pátk\w*|sobot\w*|neděl\w*)\b", re.I)


def unsupported(text, podklad):
    """Jména (velké písmeno uprostřed věty) a dny v týdnu, které nestojí v podkladu."""
    low = podklad.lower()
    toks = text.split()
    bad = []
    for i, tok in enumerate(toks):
        w = tok.strip(".,;:()„“\"'–—-!?")
        if i == 0 or len(w) < 4 or not w[0].isupper() or toks[i - 1][-1:] in ".!?:":
            continue
        if w[:min(5, len(w) - 1)].lower() not in low:
            bad.append(w)
    bad += [m.group(0) for m in WEEKDAYS.finditer(text) if m.group(0).lower()[:4] not in low]
    return sorted(set(bad))


def rewrite_item(item, cand, system):
    """Vrací (nadpis, text, podle_wiki, doplneno), kde doplneno je [(jména z webu, [odkazy])]."""
    podklad = {k: item.get(k, "") for k in ("typ", "nadpis", "text", "zivotni_data", "wiki_uvod", "wiki_dilo")}
    podklad_txt = json.dumps(podklad, ensure_ascii=False, indent=1) + json.dumps(cand or {}, ensure_ascii=False)
    user = ("Přepiš tuto položku newsletteru. Základ jsou fakta z podkladu.\n\n"
            "PODKLAD (položka):\n" + json.dumps(podklad, ensure_ascii=False, indent=1) +
            "\n\nKANDIDÁT (doplňující údaje):\n" + json.dumps(cand or {}, ensure_ascii=False, indent=1))
    if WEB:
        user += ("\n\nVYHLEDÁVÁNÍ: smíš maximálně třikrát hledat na webu, a to jen k ověření knižních údajů "
                 "(české vydání, překladatel, nakladatelství, rok vydání). Údaj z webu použij jen tehdy, když stojí "
                 "ve stránce, kterou jsi našel; nic z paměti. Odkazy na stránky, ze kterých jsi čerpal, "
                 "dej do pole \"zdroje\". Nedohledané údaje do textu nepatří.")
    user += ('\n\nVrať POUZE JSON: {"nadpis": "...", "text": "...", "podle_wiki": true nebo false, "zdroje": []}. '
             'podle_wiki je true jen tehdy, když jsi použil informace z wiki_uvod nebo wiki_dilo. '
             'zdroje jsou odkazy jen na stránky, ze kterých pochází údaje mimo podklad.')
    extra, last = "", None
    for pokus in (1, 2, 3):  # opakujeme při rozbitém JSON i při údajích bez podkladu a bez zdroje
        raw, found = call_claude(system, user + extra, web=WEB)
        raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
        try:
            m = re.search(r"\{.*\}", raw, flags=re.S)
            out = json.loads(m.group(0) if m else raw)
        except json.JSONDecodeError:
            if pokus == 3:
                raise
            continue
        nadpis, text = str(out["nadpis"]).strip(), str(out["text"]).strip()
        ok = {norm(u) for u in found}
        zdroje = [u for u in (out.get("zdroje") or []) if norm(u) in ok]   # jen odkazy, které model skutečně našel
        bad = unsupported(nadpis + ". " + text, podklad_txt)
        last = (nadpis, text, bool(out.get("podle_wiki")), [(bad, zdroje)] if bad and zdroje else [])
        if not bad or zdroje:
            break          # údaje navíc jsou buď v podkladu, nebo doložené nalezenou stránkou
        extra = ("\n\nOPRAVA: v předchozím pokusu byla jména nebo údaje bez podkladu a bez nalezeného zdroje: "
                 + ", ".join(bad) + ". Přepiš text bez nich a bez dnů v týdnu, nebo je dolož stránkou z hledání.")
        if pokus == 3:
            warn(f"U „{nadpis}“ možná chybí v podkladu: {', '.join(bad)} – zkontroluj ručně.")
    if last is None:
        raise ValueError("model nevrátil použitelný text")
    nadpis, text, podle_wiki, doplneno = last
    if not nadpis or not text:
        raise ValueError("prázdný nadpis nebo text")
    if len(nadpis.split()) > 10:
        raise ValueError(f"nadpis má {len(nadpis.split())} slov")
    if len(text) > 900:
        raise ValueError("text je příliš dlouhý")
    return nadpis, text, podle_wiki, doplneno


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY není nastaven, AI texty se nevytváří.")
        return 0
    data = json.loads((ROOT / "polozky.json").read_text(encoding="utf-8"))
    cands = {c.get("odkaz"): c for c in json.loads((ROOT / "kandidati.json").read_text(encoding="utf-8"))}
    system = ("Jsi redaktor měsíčního newsletteru čtenářského festivalu Čtu ve městě. Piš česky.\n"
              "Číslo se rozesílá kolem 21. v měsíci; měsíc čísla je " + str(data.get("mesic", "")) + ".\n\n"
              "PRAVIDLA PSANÍ:\n" + rules())
    changed, kept, webnote = [], [], []
    for it in data.get("svet_knih", []):
        if not it.get("zahrnout") or it.get("typ") == "umrti":
            continue
        if not str(it.get("wiki_uvod", "")).strip():
            kept.append(f"{it.get('nadpis', '?')} (chybí podklad)")
            continue
        try:
            nadpis, text, podle_wiki, doplneno = rewrite_item(it, cands.get(it.get("odkaz")), system)
        except Exception as e:  # jedna položka nesmí shodit celé číslo
            warn(f"AI text selhal u „{it.get('nadpis', '?')}“, ponechán původní: {e}")
            kept.append(f"{it.get('nadpis', '?')} (chyba)")
            continue
        it["nadpis"], it["text"] = nadpis, text
        it["wiki_text"] = ""                      # nový text nahrazuje wiki_text
        if podle_wiki:
            it["podle_wiki"] = True
        changed.append(nadpis)
        for bad, zdroje in doplneno:
            webnote.append(f"{nadpis}: údaje z webu ({', '.join(bad)}), zdroje: {', '.join(zdroje)}")
    data["ai"] = {"vygenerovano": datetime.date.today().isoformat()}
    json.dumps(data)                              # ověření, že jde serializovat
    (ROOT / "polozky_claude.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Přepsáno: {len(changed)}, ponecháno: {len(kept)}")
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write(f"## AI texty newsletteru ({MODEL})\n\n- přepsáno: {len(changed)}\n- ponecháno: {len(kept)}\n")
            for k in kept:
                f.write(f"  - {k}\n")
            if webnote:
                f.write("\n### Údaje doplněné z webu (zkontroluj)\n" + "\n".join(f"- {w}" for w in webnote) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
