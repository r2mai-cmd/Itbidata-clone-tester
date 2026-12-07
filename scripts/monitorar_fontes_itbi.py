#!/usr/bin/env python3
"""Monitora metadados oficiais das fontes de ITBI; não sobrescreve CSVs do site."""
import json
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TIMEOUT = 45
HEADERS = {"User-Agent": "itbidata-source-monitor/1.0 (GitHub Actions)"}

CKAN_SOURCES = {
    "porto-alegre": {
        "name": "Porto Alegre",
        "dataset": "itbi",
        "api": "https://dadosabertos.poa.br/api/3/action/package_show",
        "page": "https://dadosabertos.poa.br/dataset/itbi",
    },
    "belo-horizonte": {
        "name": "Belo Horizonte",
        "dataset": "itbi-relatorios",
        "api": "https://dados.pbh.gov.br/api/3/action/package_show",
        "page": "https://dados.pbh.gov.br/dataset/itbi-relatorios",
    },
    "fortaleza": {
        "name": "Fortaleza",
        "dataset": "dados_abertos_itbi_transacoes_imobiliarias",
        "api": "https://dados.fortaleza.ce.gov.br/api/3/action/package_show",
        "page": "https://dados.fortaleza.ce.gov.br/dataset/dados_abertos_itbi_transacoes_imobiliarias",
    },
    "recife": {
        "name": "Recife",
        "dataset": "imposto-sobre-transmissao-de-bens-imoveis-itbi",
        "api": "https://dados.recife.pe.gov.br/api/3/action/package_show",
        "page": "https://dados.recife.pe.gov.br/dataset/imposto-sobre-transmissao-de-bens-imoveis-itbi",
    },
}

SP_SOURCE = {
    "name": "São Paulo",
    "page": "https://prefeitura.sp.gov.br/fazenda/w/acesso_a_informacao/31501",
}

def get_bytes(url):
    req = Request(url, headers=HEADERS)
    with urlopen(req, timeout=TIMEOUT) as response:
        return response.read()

def get_json(url):
    return json.loads(get_bytes(url).decode("utf-8-sig"))

def monitor_ckan(key, cfg):
    url = cfg["api"] + "?" + urlencode({"id": cfg["dataset"]})
    payload = get_json(url)
    if not payload.get("success"):
        raise RuntimeError("CKAN retornou success=false")
    result = payload["result"]
    resources = []
    for resource in result.get("resources", []):
        resources.append({
            "id": resource.get("id"),
            "name": resource.get("name"),
            "format": resource.get("format"),
            "last_modified": resource.get("last_modified"),
            "created": resource.get("created"),
            "metadata_modified": resource.get("metadata_modified"),
            "size": resource.get("size"),
            "url": resource.get("url"),
        })
    resources.sort(key=lambda item: (item.get("last_modified") or item.get("metadata_modified") or item.get("created") or ""), reverse=True)
    return {
        "name": cfg["name"],
        "portal": cfg["page"],
        "dataset_id": result.get("id"),
        "dataset_title": result.get("title"),
        "metadata_created": result.get("metadata_created"),
        "metadata_modified": result.get("metadata_modified"),
        "resources_count": len(resources),
        "resources": resources,
        "status": "ok",
    }

class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            attrs = dict(attrs)
            href = attrs.get("href", "")
            title = attrs.get("title", "")
            text = attrs.get("aria-label", "")
            if href:
                self.links.append({"href": href, "title": title, "label": text})

def monitor_sp():
    html = get_bytes(SP_SOURCE["page"]).decode("utf-8", "replace")
    parser = LinkParser()
    parser.feed(html)
    links = []
    for link in parser.links:
        combined = " ".join([link["href"], link["title"], link["label"]])
        if re.search(r"2026", combined, re.I) and re.search(r"\.xlsx?(?:$|[?#])|\.ods(?:$|[?#])", link["href"], re.I):
            href = link["href"]
            if href.startswith("/"):
                href = "https://prefeitura.sp.gov.br" + href
            links.append({"label": link["title"] or link["label"] or "Arquivo 2026", "url": href})
    # Preserva a detecção do link mesmo se o portal mudar a marcação HTML.
    return {
        "name": SP_SOURCE["name"],
        "portal": SP_SOURCE["page"],
        "year_2026_files": links,
        "status": "ok" if links else "review",
        "note": None if links else "Não foi possível localizar automaticamente os links de 2026; conferir a página oficial.",
    }

def main():
    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "purpose": "Monitoramento de metadados oficiais. Nenhum CSV publicado pelo site é alterado por esta rotina.",
        "sources": {},
    }
    failures = []
    for key, cfg in CKAN_SOURCES.items():
        try:
            report["sources"][key] = monitor_ckan(key, cfg)
        except Exception as exc:
            report["sources"][key] = {
                "name": cfg["name"], "portal": cfg["page"],
                "status": "error", "error": f"{type(exc).__name__}: {exc}",
            }
            failures.append(key)
    try:
        report["sources"]["sao-paulo"] = monitor_sp()
        if report["sources"]["sao-paulo"]["status"] != "ok":
            failures.append("sao-paulo")
    except Exception as exc:
        report["sources"]["sao-paulo"] = {
            "name": SP_SOURCE["name"], "portal": SP_SOURCE["page"],
            "status": "error", "error": f"{type(exc).__name__}: {exc}",
        }
        failures.append("sao-paulo")

    out = "docs/data/status-fontes.json"
    with open(out, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failures:
        print("Falha ou revisão necessária em: " + ", ".join(failures), file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
