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


def call_claude(system, user):
    body = json.dumps({"model": MODEL, "max_tokens": 2000, "system": system,
                       "messages": [{"role": "user", "content": user}]}).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"Content-Type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=90) as r:
        res = json.load(r)
    return "".join(b.get("text", "") for b in res["content"])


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
    podklad = {k: item.get(k, "") for k in ("typ", "nadpis", "text", "zivotni_data", "wiki_uvod", "wiki_dilo")}
    podklad_txt = json.dumps(podklad, ensure_ascii=False, indent=1) + json.dumps(cand or {}, ensure_ascii=False)
    user = ("Přepiš tuto položku newsletteru. Použij jen fakta z podkladu.\n\n"
            "PODKLAD (položka):\n" + json.dumps(podklad, ensure_ascii=False, indent=1) +
            "\n\nKANDIDÁT (doplňující údaje):\n" + json.dumps(cand or {}, ensure_ascii=False, indent=1) +
            '\n\nVrať POUZE JSON: {"nadpis": "...", "text": "...", "podle_wiki": true nebo false}. '
            'podle_wiki je true jen tehdy, když jsi použil informace z wiki_uvod nebo wiki_dilo.')
    extra, last = "", None
    for pokus in (1, 2, 3):  # opakujeme při rozbitém JSON i při jménech, která nejsou v podkladu
        raw = call_claude(system, user + extra)
        raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
        try:
            out = json.loads(raw)
        except json.JSONDecodeError:
            if pokus == 3:
                raise
            continue
        nadpis, text = str(out["nadpis"]).strip(), str(out["text"]).strip()
        last = (nadpis, text, bool(out.get("podle_wiki")))
        bad = unsupported(nadpis + ". " + text, podklad_txt)
        if not bad:
            break
        extra = ("\n\nOPRAVA: v předchozím pokusu byla jména nebo údaje, které nejsou v podkladu: "
                 + ", ".join(bad) + ". Přepiš text jen z podkladu, bez nich a bez dnů v týdnu.")
        if pokus == 3:
            warn(f"U „{nadpis}“ možná chybí v podkladu: {', '.join(bad)} – zkontroluj ručně.")
    if last is None:
        raise ValueError("model nevrátil použitelný text")
    nadpis, text, podle_wiki = last
    if not nadpis or not text:
        raise ValueError("prázdný nadpis nebo text")
    if len(nadpis.split()) > 10:
        raise ValueError(f"nadpis má {len(nadpis.split())} slov")
    if len(text) > 900:
        raise ValueError("text je příliš dlouhý")
    return nadpis, text, podle_wiki


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY není nastaven, AI texty se nevytváří.")
        return 0
    data = json.loads((ROOT / "polozky.json").read_text(encoding="utf-8"))
    cands = {c.get("odkaz"): c for c in json.loads((ROOT / "kandidati.json").read_text(encoding="utf-8"))}
    system = ("Jsi redaktor měsíčního newsletteru čtenářského festivalu Čtu ve městě. Piš česky.\n"
              "Číslo se rozesílá kolem 21. v měsíci; měsíc čísla je " + str(data.get("mesic", "")) + ".\n\n"
              "PRAVIDLA PSANÍ:\n" + rules())
    changed, kept = [], []
    for it in data.get("svet_knih", []):
        if not it.get("zahrnout") or it.get("typ") == "umrti":
            continue
        if not str(it.get("wiki_uvod", "")).strip():
            kept.append(f"{it.get('nadpis', '?')} (chybí podklad)")
            continue
        try:
            nadpis, text, podle_wiki = rewrite_item(it, cands.get(it.get("odkaz")), system)
        except Exception as e:  # jedna položka nesmí shodit celé číslo
            warn(f"AI text selhal u „{it.get('nadpis', '?')}“, ponechán původní: {e}")
            kept.append(f"{it.get('nadpis', '?')} (chyba)")
            continue
        it["nadpis"], it["text"] = nadpis, text
        it["wiki_text"] = ""                      # nový text nahrazuje wiki_text
        if podle_wiki:
            it["podle_wiki"] = True
        changed.append(nadpis)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
