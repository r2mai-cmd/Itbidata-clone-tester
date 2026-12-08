#!/usr/bin/env python3
"""Baixa e normaliza as bases anuais de ITBI de Porto Alegre e São Paulo.

A saída mantém o layout de 18 colunas consumido pelo site.
Falha de forma fechada quando a fonte muda de estrutura ou vem incompleta.
"""
import argparse
import csv
import io
import re
import sys
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "docs" / "data"
POA_URL = (
    "https://dadosabertos.poa.br/dataset/dd8ee5be-06f4-4107-a3bf-5e15aebba6c1/"
    "resource/b4cf6e78-6cb9-41f7-8ef7-57dc67feda0c/download/itbi-2026.zip"
)
SP_URL = (
    "https://prefeitura.sp.gov.br/cidade/secretarias/upload/fazenda/arquivos/itbi/"
    "GUIAS%20DE%20ITBI%20PAGAS%20%2826112026%29.xlsx"
)
COLS = 18
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ITBIDATA/1.0)"}


def download(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=120) as response:
        body = response.read()
    if len(body) < 1000:
        raise RuntimeError(f"Download suspeitosamente pequeno: {url} ({len(body)} bytes)")
    return body


def as_date(value):
    if isinstance(value, (datetime, date)):
        return value.date() if isinstance(value, datetime) else value
    if value is None:
        return None
    text = str(value).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            pass
    return None


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else format(value, ".15g")
    return str(value).strip()


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";", quotechar="'", quoting=csv.QUOTE_MINIMAL)
        writer.writerows(rows)


def update_poa():
    archive = download(POA_URL)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise RuntimeError("ZIP oficial de Porto Alegre não contém CSV.")
        # Preferir arquivo cujo nome identifique 2026; senão, exigir arquivo único.
        preferred = [n for n in csv_names if "2026" in Path(n).name]
        if len(preferred) == 1:
            selected = preferred[0]
        elif len(csv_names) == 1:
            selected = csv_names[0]
        else:
            raise RuntimeError(f"ZIP ambíguo; CSVs encontrados: {csv_names}")
        raw = zf.read(selected)

    text = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise RuntimeError("Não foi possível decodificar CSV de Porto Alegre.")

    rows = []
    reader = csv.reader(io.StringIO(text), delimiter=";", quotechar='"')
    source_has_numero_guia = False
    for row in reader:
        if not row or not any(str(x).strip() for x in row):
            continue
        # A versão atual do portal acrescentou numero_guia como primeira coluna.
        # O site usa o layout legado de 18 campos; descartamos apenas esse ID
        # adicional, identificado pelo cabeçalho oficial, nunca por posição às cegas.
        if not rows:
            first = str(row[0]).strip().strip("'").strip('"').lstrip("\\ufeff").lower()
            if len(row) == COLS + 1 and first == "numero_guia":
                source_has_numero_guia = True
                row = row[1:]
        elif source_has_numero_guia and len(row) == COLS + 1:
            row = row[1:]
        if len(row) != COLS:
            raise RuntimeError(
                f"Porto Alegre: esperado {COLS} colunas compatíveis, recebido {len(row)}."
            )
        rows.append([str(x).strip() for x in row])
    if len(rows) < 1000:
        raise RuntimeError(f"Porto Alegre: apenas {len(rows)} linhas; atualização recusada.")
    # O script de estatísticas existente valida datas e filtra 2026.
    if not any("2026" in " ".join(row[:2]) for row in rows[1:]):
        raise RuntimeError("Porto Alegre: não foram encontrados registros de 2026.")
    target = DATA / "itbi-2026.csv"
    write_csv(target, rows)
    print(f"Porto Alegre: {len(rows):,} linhas importadas de {selected}.")


def update_sp():
    body = download(SP_URL)
    workbook = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    output = []
    valid_dates = 0
    sheet_counts = {}
    sheet_previews = {}
    for sheet in workbook.worksheets:
        count = 0
        preview = []
        for values in sheet.iter_rows(values_only=True):
            cells = list(values)
            if not any(v is not None and str(v).strip() for v in cells):
                continue
            if len(preview) < 12:
                preview.append([cell_text(v) for v in cells[:24]])
            # A planilha pode conter títulos e cabeçalhos; aceitar apenas linhas
            # transacionais com data na primeira coluna e valor numérico na terceira.
            if len(cells) < COLS:
                continue
            # A planilha oficial passou a carregar campos adicionais à direita.
            # O layout consumido pelo site permanece nas 18 primeiras colunas:
            # data estimada, data paga, valor, percentual, uso, endereço etc.
            # Não rejeitar a linha por metadados/colunas novas anexadas ao final;
            # preservar estritamente o contrato legado e descartar apenas a cauda.
            paid_date = as_date(cells[0])
            try:
                amount = float(str(cells[2]).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if paid_date is None or amount <= 0:
                continue
            if paid_date.year not in (2025, 2026):
                continue
            output.append([cell_text(v) for v in cells[:COLS]])
            count += 1
            if paid_date.year == 2026:
                valid_dates += 1
        sheet_counts[sheet.title] = count
        sheet_previews[sheet.title] = preview
    workbook.close()
    if len(output) < 1000 or valid_dates < 100:
        print("Diagnóstico da planilha oficial de São Paulo:")
        for title, preview in sheet_previews.items():
            print(f"ABA {title!r}:")
            for row in preview:
                print(repr(row))
        print(f"Contagem por aba: {sheet_counts}")
        raise RuntimeError(
            f"São Paulo: base insuficiente ({len(output)} registros; "
            f"{valid_dates} pagamentos em 2026); atualização recusada."
        )
    target = DATA / "itbi-sp-2026.csv"
    write_csv(target, output)
    print(
        f"São Paulo: {len(output):,} linhas importadas; "
        f"{valid_dates:,} pagamentos em 2026; abas: {sheet_counts}"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--city", choices=("poa", "sp", "all"), default="all")
    args = parser.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    if args.city in ("poa", "all"):
        update_poa()
    if args.city in ("sp", "all"):
        update_sp()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        raise
