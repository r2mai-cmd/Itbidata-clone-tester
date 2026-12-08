#!/usr/bin/env python3
"""Atualiza os CSVs anuais de ITBI de SP, BH e Recife com validação fail-closed."""
import csv
import io
import json
import re
import sys
import time
import unicodedata
import urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
UA = "itbidata-data-updater/1.0 (+https://itbidata.com.br)"
SP_URL = "https://prefeitura.sp.gov.br/cidade/secretarias/upload/fazenda/arquivos/itbi/GUIAS%20DE%20ITBI%20PAGAS%20%2826112026%29.xlsx"
BH_API = "https://dados.pbh.gov.br/api/3/action/package_show?id=itbi-relatorios"
RECIFE_URL = "https://dados.recife.pe.gov.br/dataset/ae32808e-ab98-4fe4-bacf-a72b2ac14551/resource/fc95e204-a121-4b7a-94b2-e4420539c0d1/download/itbi_2026.csv"

def get(url):
    last_error = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as response:
                body = response.read()
                if len(body) < 1000:
                    raise RuntimeError(f"Download suspeitamente pequeno ({len(body)} bytes): {url}")
                return body
        except Exception as exc:
            last_error = exc
            if attempt < 3:
                wait = 5 * (2 ** attempt)
                print(f"Download falhou (tentativa {attempt + 1}/4): {exc}; nova tentativa em {wait}s")
                time.sleep(wait)
    raise last_error

def decode_csv(body):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return body.decode(enc)
        except UnicodeDecodeError:
            pass
    raise RuntimeError("Não foi possível decodificar CSV")

def rows_from_csv(text):
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";"
    return list(csv.reader(io.StringIO(text), dialect))

def parse_date(value):
    if isinstance(value, (datetime, date)):
        return value.date() if isinstance(value, datetime) else value
    value = str(value or "").strip().strip('"').strip("'")
    if not value:
        return None
    # ISO com ou sem hora/fuso, datas locais e variações das prefeituras.
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.date()
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y", "%Y/%m/%d", "%Y-%m-%d", "%d-%m-%Y",
                "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%d/%m/%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%d/%m/%Y %H:%M", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(value[:19], fmt).date()
        except ValueError:
            continue
    return None

def validate_rows(rows, label, min_rows=20):
    if not rows or len(rows) < min_rows:
        raise RuntimeError(f"{label}: somente {len(rows) if rows else 0} linhas; atualização rejeitada")
    width = max(len(r) for r in rows)
    if width < 18:
        raise RuntimeError(f"{label}: esperado layout de pelo menos 18 colunas; encontrado {width}")
    # Examina todas as colunas: cada prefeitura posiciona a data da transação
    # de forma diferente. Só aceita datas completas, nunca ano isolado.
    dates = [parsed for row in rows[1:] for value in row
             if (parsed := parse_date(value)) is not None]
    if not dates or max(dates).year != 2026:
        raise RuntimeError(f"{label}: não foi possível confirmar registros de 2026")
    return max(dates), len(rows) - 1

def write_atomic(path, rows):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";", lineterminator="\n")
        writer.writerows(rows)
    tmp.replace(path)

def update_recife():
    text = decode_csv(get(RECIFE_URL))
    rows = rows_from_csv(text)
    latest, count = validate_rows(rows, "Recife")
    write_atomic(DATA / "itbi-recife-2026.csv", rows)
    print(f"Recife: {count} registros; data mais recente {latest}")

def update_bh():
    meta = json.loads(get(BH_API).decode("utf-8"))
    if not meta.get("success"):
        raise RuntimeError("API CKAN de Belo Horizonte retornou success=false")
    resources = []
    for resource in meta.get("result", {}).get("resources", []):
        name = str(resource.get("name") or "")
        if re.search(r"\b2026\b", name) and str(resource.get("format", "")).upper() == "CSV" and resource.get("url"):
            resources.append(resource)
    if not resources:
        raise RuntimeError("Nenhum recurso CSV mensal de 2026 encontrado em Belo Horizonte")
    resources.sort(key=lambda r: str(r.get("name")))

    canonical_header = [
        "DATA_ESTIMATIVA", "DATA_PAGAMENTO", "VALOR", "PERC", "USO",
        "LOGRADOURO", "NUMERO", "UNIDADE", "COMPL", "BAIRRO", "CEP",
        "AREA_TERRENO", "AREA_TOTAL", "AREA_PRIV", "ANO_CONST",
        "MATRICULA", "CARTORIO", "SITUACAO"
    ]
    combined, seen = [canonical_header], set()
    for resource in resources:
        rows = rows_from_csv(decode_csv(get(resource["url"])))
        if not rows:
            continue
        normalize = lambda value: re.sub(r"\s+", " ", str(value or "").replace("\ufeff", "").strip().strip('"').strip("'")).strip().lower()
        positions = {normalize(value): idx for idx, value in enumerate(rows[0])}

        def value(row, *names):
            for name in names:
                idx = positions.get(normalize(name))
                if idx is not None and idx < len(row):
                    return str(row[idx] or "").strip().strip('"').strip("'")
            return ""

        for row in rows[1:]:
            if not row or not any(str(x).strip() for x in row):
                continue
            # A PBH passou a publicar "Endereco Completo" em alguns meses,
            # mantendo as demais 14 colunas do novo layout. Aceitar ambos os
            # nomes evita rejeitar o mês inteiro por essa variação de cabeçalho.
            has_address = any(name in ("endereco", "endereco completo") for name in positions)
            if has_address and "data quitacao" in positions:
                address = value(row, "Endereco Completo", "Endereço Completo", "Endereco", "Endereço")
                bairro = value(row, "Bairro")
                year = value(row, "Ano de Construcao (Unidade)", "Ano de Construção (Unidade)")
                area_terrain = value(row, "Area Terreno Total", "Área Terreno Total")
                area_built = value(row, "Area Construida Adquirida", "Área Construída Adquirida")
                area_acquired = value(row, "Area Adquirida (Unidades Somadas)", "Área Adquirida (Unidades Somadas)")
                construction = value(row, "Tipo Construtivo Preponderante")
                occupancy = value(row, "Descricao Tipo Ocupacao (Unidade)", "Descrição Tipo Ocupação (Unidade)")
                fraction = value(row, "Fracao Ideal Adquirida", "Fração Ideal Adquirida")
                base = value(row, "Valor Base Calculo", "Valor Base Cálculo")
                paid = value(row, "Data Quitacao", "Data Quitação")
                aligned = [
                    "", paid, base, fraction, occupancy or construction,
                    address, "", "", construction, bairro, "",
                    area_terrain, area_built, area_acquired, year,
                    "", "", "CONCLUIDO"
                ]
            elif len(row) >= 18:
                aligned = [str(row[i] or "").strip().strip('"').strip("'") for i in range(18)]
            else:
                raise RuntimeError(f"Layout BH inesperado em {resource.get('name')}: {len(row)} colunas")
            key = tuple(aligned)
            if key not in seen:
                seen.add(key)
                combined.append(aligned)

    latest, count = validate_rows(combined, "Belo Horizonte")
    write_atomic(DATA / "itbi-bh-2026.csv", combined)
    print(f"Belo Horizonte: {count} registros; {len(resources)} relatórios mensais; data mais recente {latest}")

def update_sp():
    from openpyxl import load_workbook
    body = get(SP_URL)
    workbook = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    output, header, seen = [], None, set()
    for sheet in workbook.worksheets:
        for raw in sheet.iter_rows(values_only=True):
            row = list(raw)
            while row and row[-1] is None:
                row.pop()
            if not row:
                continue
            # A planilha oficial pode ter títulos acima da tabela; identificar a linha de cabeçalho.
            normalized = [str(v or "").strip().lower() for v in row]
            joined = " ".join(normalized)
            nonempty = [v for v in row if v is not None and str(v).strip()]
            def header_key(value):
                value = unicodedata.normalize("NFKD", str(value or "").strip().lower())
                return "".join(ch for ch in value if not unicodedata.combining(ch))
            normalized_headers = [header_key(value) for value in nonempty]
            date_header = any("data" in value for value in normalized_headers)
            base_header = any("base" in value and "calcul" in value for value in normalized_headers)
            if header is None and date_header and base_header and len(nonempty) >= 12:
                # O arquivo da PMSP pode trazer colunas finais vazias/mescladas.
                header = [str(v or "").strip() for v in row]
                while len(header) < 18:
                    header.append("")
                header = header[:18]
                output.append(header)
                continue
            if header is None:
                continue
            values = row[:18]
            if len(values) < 18:
                values += [None] * (18 - len(values))
            if not any(v is not None for v in values):
                continue
            formatted = []
            for index, value in enumerate(values):
                if isinstance(value, (datetime, date)):
                    formatted.append(value.strftime("%d/%m/%Y"))
                elif index in (0, 1) and isinstance(value, (int, float)) and 30000 <= value <= 60000:
                    # Algumas abas armazenam datas como serial Excel sem estilo de data.
                    from openpyxl.utils.datetime import from_excel
                    formatted.append(from_excel(value, workbook.epoch).strftime("%d/%m/%Y"))
                else:
                    formatted.append("" if value is None else str(value).strip())
            key = tuple(formatted)
            if key not in seen:
                seen.add(key)
                output.append(formatted)
    workbook.close()
    latest, count = validate_rows(output, "São Paulo")
    write_atomic(DATA / "itbi-sp-2026.csv", output)
    print(f"São Paulo: {count} registros; data mais recente {latest}")

def main():
    # Cada município é independente: falha em uma fonte não bloqueia as demais.
    # Cada CSV só é substituído depois de download e validação completos.
    tasks = [
        ("Belo Horizonte", update_bh),
        ("Recife", update_recife),
    ]
    successes, failures = [], []
    for city, task in tasks:
        try:
            task()
            successes.append(city)
        except Exception as exc:
            failures.append((city, str(exc)))
            print(f"::warning::{city}: atualização não aplicada: {exc}")
    print(f"Resumo: {len(successes)} cidade(s) atualizada(s); {len(failures)} com falha.")
    if failures:
        print("Falhas: " + "; ".join(f"{city}: {reason}" for city, reason in failures))
    if not successes:
        raise RuntimeError("Nenhuma cidade foi atualizada; nenhum CSV será publicado.")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{exc}", file=sys.stderr)
        raise
