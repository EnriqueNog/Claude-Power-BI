#!/usr/bin/env python3
"""Gera um diretório de índice hierárquico para um projeto Power BI .pbip (TMDL + PBIR).

Uso:
    python generate_index.py <caminho-do-projeto>  [--out _index]

<caminho-do-projeto> pode ser:
    - o arquivo Projeto.pbip
    - a pasta raiz que contém Projeto.SemanticModel/ e Projeto.Report/
    - a própria pasta Projeto.SemanticModel/

O índice é um ARTEFATO DERIVADO. Nunca edite à mão; rode o script de novo.
A fonte da verdade é sempre o TMDL/PBIR.
"""
from __future__ import annotations
import argparse, os, re, sys, json
from pathlib import Path
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Localização das pastas do projeto
# ---------------------------------------------------------------------------

def resolve_paths(target: Path):
    """Retorna (raiz, semantic_dir, report_dir). report_dir pode ser None."""
    if target.is_file() and target.suffix.lower() == ".pbip":
        root = target.parent
    elif target.is_dir() and target.name.endswith(".SemanticModel"):
        root = target.parent
    else:
        root = target
    sem = next(root.glob("*.SemanticModel"), None)
    if sem is None and target.name.endswith(".SemanticModel"):
        sem = target
    if sem is None:
        sys.exit(f"ERRO: nenhuma pasta *.SemanticModel encontrada em {root}")
    rep = next(root.glob("*.Report"), None)
    return root, sem, rep


def definition_dir(sem: Path) -> Path:
    d = sem / "definition"
    if not d.is_dir():
        sys.exit(f"ERRO: {sem} não está em formato TMDL (pasta definition/ ausente). "
                 f"Converta o modelo para TMDL antes de indexar.")
    return d

# ---------------------------------------------------------------------------
# Parsing leve de TMDL (texto, sem dependências)
# ---------------------------------------------------------------------------

# --- Decodificação de escapes de string M ---------------------------------
_M_ESCAPE = {"lf": "\n", "cr": "\r", "tab": "\t", "#": "#"}


def decode_m_string(s: str) -> str:
    """Decodifica escapes M: #(lf)->\\n, #(tab)->\\t, #(cr)->\\r, "" -> ", #(####)->unicode."""
    s = s.replace('""', '"')

    def repl(mt):
        body = mt.group(1)
        parts = body.split(",")
        out = []
        for p in parts:
            p = p.strip()
            if p in _M_ESCAPE:
                out.append(_M_ESCAPE[p])
            elif re.fullmatch(r"[0-9A-Fa-f]{4}", p):
                out.append(chr(int(p, 16)))
            else:
                out.append(mt.group(0))
        return "".join(out)

    return re.sub(r"#\(([^)]*)\)", repl, s)


def _read_m_string(code: str, i: int):
    """Lê uma string M iniciando no índice i (que aponta para a aspa de abertura).
    Trata "" como aspa escapada. Retorna (conteudo_bruto, indice_apos_fechamento)."""
    assert code[i] == '"'
    i += 1
    buf = []
    while i < len(code):
        c = code[i]
        if c == '"':
            if i + 1 < len(code) and code[i + 1] == '"':  # "" escapado
                buf.append('""')
                i += 2
                continue
            return "".join(buf), i + 1
        buf.append(c)
        i += 1
    return "".join(buf), i  # string não fechada (M malformado)


def _split_top_args(code: str, start: int):
    """A partir de '(' em start, devolve a lista de argumentos do nível superior,
    respeitando aninhamento de () [] {} e strings. Retorna (args, indice_apos_fechamento)."""
    assert code[start] == "("
    i = start + 1
    depth = 0
    args, cur = [], []
    while i < len(code):
        c = code[i]
        if c == '"':
            raw, j = _read_m_string(code, i)
            cur.append('"' + raw + '"')
            i = j
            continue
        if c in "([{":
            depth += 1
            cur.append(c)
        elif c in ")]}":
            if c == ")" and depth == 0:
                args.append("".join(cur))
                return args, i + 1
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            args.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    return args, i


def _string_literal_value(arg: str):
    """Se o argumento for (ou começar com) uma string literal, retorna seu valor bruto."""
    arg = arg.strip()
    if arg.startswith('"'):
        raw, _ = _read_m_string(arg, 0)
        return raw
    return None


def extract_sql(m_code: str):
    """Extrai a query SQL real do M. Procura Value.NativeQuery(...) e pega o 2º argumento
    (a string da query), respeitando aninhamento. Cobre também [Query="..."] e Databricks.Query.
    Retorna (sql, metodo) ou (None, None)."""
    # 1) Value.NativeQuery(source, "SELECT ...", ...)
    for mt in re.finditer(r"Value\.NativeQuery\s*\(", m_code):
        paren = m_code.find("(", mt.end() - 1)
        args, _ = _split_top_args(m_code, paren)
        if len(args) >= 2:
            raw = _string_literal_value(args[1])
            if raw is not None:
                return decode_m_string(raw).strip(), "Value.NativeQuery"
    # 2) [Query="SELECT ..."] (conector nativo com query custom)
    mq = re.search(r"\[\s*Query\s*=\s*", m_code)
    if mq:
        idx = m_code.find('"', mq.end())
        if idx != -1:
            raw, _ = _read_m_string(m_code, idx)
            return decode_m_string(raw).strip(), "Query"
    # 3) Databricks.Query(source, "SELECT ...")
    for mt in re.finditer(r"Databricks\.Query\s*\(", m_code):
        paren = m_code.find("(", mt.end() - 1)
        args, _ = _split_top_args(m_code, paren)
        if len(args) >= 2:
            raw = _string_literal_value(args[1])
            if raw is not None:
                return decode_m_string(raw).strip(), "Databricks.Query"
    return None, None


def parse_table_file(path: Path):
    """Extrai colunas, medidas, hierarquias, partição e query de um arquivo de tabela TMDL."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    table_name, columns, calc_columns, measures, hierarchies = None, [], [], [], []
    partition_mode, m_lines, in_partition = None, [], False
    partition_src = None  # texto após 'source =' na linha da partição (m | calculated | ...)

    for i, raw in enumerate(lines, start=1):
        s = raw.strip()
        mt = re.match(r"^table\s+(.+)$", s)
        if mt and table_name is None:
            table_name = mt.group(1).strip().strip("'")
            continue
        mc = re.match(r"^column\s+([^=]+?)(\s*=)?\s*$", s)
        if mc:
            name = mc.group(1).strip().strip("'")
            if mc.group(2):  # 'column x =' → coluna calculada (DAX)
                calc_columns.append((name, i))
            else:
                columns.append(name)
            continue
        mm = re.match(r"^measure\s+([^=]+?)\s*=", s)
        if mm:
            measures.append((mm.group(1).strip().strip("'"), i))
            continue
        mh = re.match(r"^hierarchy\s+(.+)$", s)
        if mh:
            hierarchies.append((mh.group(1).strip().strip("'"), i))
            continue
        mp = re.match(r"^partition\s+.+?=\s*(\w+)?", s)
        if mp:
            in_partition = True
            partition_src = (mp.group(1) or "").strip() or None
            mmode = re.search(r"mode:\s*(\w+)", "\n".join(lines[i-1:i+2]))
            partition_mode = mmode.group(1) if mmode else partition_src
            continue
        if in_partition:
            m_lines.append(raw)

    m_code = "\n".join(m_lines)
    sql, sql_method = extract_sql(m_code) if m_code else (None, None)
    name = table_name or path.stem
    is_auto_date = bool(re.match(r"^(LocalDateTable|DateTableTemplate)_", name))
    # Detecção estrutural (sem depender de nome fixo): tabela que só tem medidas,
    # sem colunas nem colunas calculadas — logo, sem partição de dados própria.
    is_measure_table = (len(columns) == 0 and len(calc_columns) == 0 and len(measures) > 0)

    # corpo da partição sem a primeira linha de propriedades (mode:/source =)
    body = "\n".join(l for l in m_lines if l.strip()
                     and not l.strip().startswith(("mode:", "source ="))).strip()
    # tabela calculada DAX: 'partition X = calculated' (corpo é DAX, não M)
    is_calculated = (partition_src == "calculated")
    dax_body = body if is_calculated else None

    ptype = classify_partition(partition_src, sql_method, is_measure_table,
                               is_calculated, m_code)
    return {
        "name": name,
        "file": path,
        "columns": columns,
        "calc_columns": calc_columns,
        "measures": measures,
        "hierarchies": hierarchies,
        "mode": partition_mode,
        "sql": sql,
        "sql_method": sql_method,
        "m_code": m_code.strip() if m_code else None,
        "dax_body": dax_body,
        "ptype": ptype,
        "is_auto_date": is_auto_date,
        "is_measure_table": is_measure_table,
    }


def classify_partition(src, sql_method, is_measure_table, is_calculated, m_code):
    """Classifica o tipo de partição em vez de um balde 'navegação' único (anexo, item 1)."""
    if is_calculated:
        return "dax_calculated"
    if sql_method == "Value.NativeQuery" or sql_method == "Databricks.Query":
        return "databricks_native_query"
    if sql_method == "Query":
        return "databricks_query_param"
    if is_measure_table:
        return "measures_table"
    if m_code and re.search(r"Table\.FromRows\s*\(\s*Json\.Document", m_code):
        return "inline_enter_data"
    if m_code:
        return "m_navigation"
    return "measures_table" if is_measure_table else "desconhecido"


PTYPE_LABEL = {
    "databricks_native_query": "Databricks (NativeQuery)",
    "databricks_query_param": "Databricks ([Query=...])",
    "dax_calculated": "tabela calculada (DAX)",
    "inline_enter_data": "dados inline (enter data)",
    "measures_table": "tabela de medidas",
    "m_navigation": "navegação M (catálogo)",
    "desconhecido": "desconhecido",
}


def parse_relationships(path: Path):
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig")
    rels = []
    for block in re.split(r"\n(?=relationship\s)", text):
        if not block.strip().startswith("relationship"):
            continue
        frm = re.search(r"fromColumn:\s*(.+)", block)
        to = re.search(r"toColumn:\s*(.+)", block)
        cross = re.search(r"crossFilteringBehavior:\s*(\w+)", block)
        card = re.search(r"toCardinality:\s*(\w+)", block)
        active = "isActive: false" not in block
        if frm and to:
            frm_s, to_s = frm.group(1).strip(), to.group(1).strip()
            touches_auto = bool(re.search(r"(LocalDateTable|DateTableTemplate)_", frm_s + to_s))
            rels.append({
                "from": frm_s,
                "to": to_s,
                "cross": cross.group(1) if cross else "single",
                "cardinality": card.group(1) if card else "one",
                "active": active,
                "auto_date": touches_auto,
            })
    return rels


def parse_expressions(path: Path):
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    # mapa nome->linha
    starts = []
    for i, raw in enumerate(lines, start=1):
        me = re.match(r"^expression\s+([^=]+?)\s*=", raw.strip())
        if me:
            starts.append((me.group(1).strip().strip("'"), i))
    # extrai SQL por bloco (do start de uma expressão até o start da próxima)
    exprs = []
    for idx, (name, ln) in enumerate(starts):
        end = starts[idx + 1][1] - 1 if idx + 1 < len(starts) else len(lines)
        block = "\n".join(lines[ln - 1:end])
        sql, method = extract_sql(block)
        exprs.append({"name": name, "line": ln, "sql": sql, "sql_method": method})
    return exprs


def parse_roles(definition: Path):
    """RLS/OLS roles em definition/roles/*.tmdl (lista nomes + nº de filtros de tabela)."""
    roles_dir = definition / "roles"
    out = []
    if roles_dir.is_dir():
        for f in sorted(roles_dir.glob("*.tmdl")):
            txt = f.read_text(encoding="utf-8-sig")
            mr = re.search(r"^role\s+(.+)$", txt, re.MULTILINE)
            name = mr.group(1).strip().strip("'") if mr else f.stem
            n_filters = len(re.findall(r"tablePermission\s", txt))
            out.append({"name": name, "file": f, "filters": n_filters})
    return out


def list_dir_objects(definition: Path, subdir: str, keyword: str):
    """Lista objetos simples (perspectives, etc.) por arquivo numa subpasta."""
    d = definition / subdir
    out = []
    if d.is_dir():
        for f in sorted(d.glob("*.tmdl")):
            txt = f.read_text(encoding="utf-8-sig")
            mr = re.search(rf"^{keyword}\s+(.+)$", txt, re.MULTILINE)
            out.append({"name": mr.group(1).strip().strip("'") if mr else f.stem, "file": f})
    return out


def find_calc_groups(tables):
    """Grupos de cálculo aparecem como calculationGroup dentro de um arquivo de tabela."""
    out = []
    for t in tables:
        txt = t["file"].read_text(encoding="utf-8-sig")
        if re.search(r"^\s*calculationGroup", txt, re.MULTILINE):
            items = re.findall(r"calculationItem\s+(.+)", txt)
            out.append({"name": t["name"], "file": t["file"],
                        "items": [x.strip().strip("'").split("=")[0].strip() for x in items]})
    return out


# ---------------------------------------------------------------------------
# Parsing leve de PBIR (relatório / visuais)
# ---------------------------------------------------------------------------

def parse_report(report_dir: Path):
    pages = []
    pages_root = report_dir / "definition" / "pages"
    if not pages_root.is_dir():
        return pages  # formato legado (report.json) — não suportado aqui
    for page_json in sorted(pages_root.glob("*/page.json")):
        try:
            data = json.loads(page_json.read_text(encoding="utf-8-sig"))
        except Exception:
            data = {}
        name = data.get("displayName") or page_json.parent.name
        visuals = []
        vis_root = page_json.parent / "visuals"
        if vis_root.is_dir():
            for vj in sorted(vis_root.glob("*/visual.json")):
                try:
                    vd = json.loads(vj.read_text(encoding="utf-8-sig"))
                    vtype = vd.get("visual", {}).get("visualType", "?")
                except Exception:
                    vtype = "?"
                visuals.append({"type": vtype, "file": vj})
        pages.append({"name": name, "file": page_json, "visuals": visuals})
    return pages

# ---------------------------------------------------------------------------
# Escrita do índice
# ---------------------------------------------------------------------------

def rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def sql_status(t):
    """Status da partição classificado por tipo (anexo, item 1)."""
    return PTYPE_LABEL.get(t["ptype"], t["ptype"])


def write_index(root, sem, rep, out_dir, tables, rels, exprs, pages,
                roles, perspectives, field_params, calc_groups):
    out = root / out_dir
    (out / "tables").mkdir(parents=True, exist_ok=True)
    (out / "measures").mkdir(parents=True, exist_ok=True)
    dfn = definition_dir(sem)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    real_tables = [t for t in tables if not t["is_auto_date"]]
    auto_tables = [t for t in tables if t["is_auto_date"]]
    total_measures = sum(len(t["measures"]) for t in real_tables)
    total_hier = sum(len(t["hierarchies"]) for t in real_tables)
    total_calc_cols = sum(len(t["calc_columns"]) for t in real_tables)
    real_rels = [r for r in rels if not r["auto_date"]]

    # ---- INDEX.md raiz ----
    idx = [f"# Índice do modelo — {sem.name}",
           f"\n> Gerado em {stamp}. **Artefato derivado — não editar à mão.** "
           f"Rode `generate_index.py` para atualizar. Fonte da verdade: TMDL/PBIR.\n",
           "## Resumo",
           f"- Tabelas: **{len(real_tables)}**",
           f"- Medidas: **{total_measures}**",
           f"- Relacionamentos: **{len(real_rels)}**",
           f"- Hierarquias: **{total_hier}**  · Colunas calculadas: **{total_calc_cols}**",
           f"- Grupos de cálculo: **{len(calc_groups)}**  · Roles (RLS): **{len(roles)}**  "
           f"· Perspectivas: **{len(perspectives)}**  · Parâmetros de campo: **{len(field_params)}**",
           f"- Expressões/parâmetros compartilhados: **{len(exprs)}**",
           f"- Páginas de relatório: **{len(pages)}**\n"]
    # auto date/time NÃO é tratado como erro; é ignorado por completo em todas as camadas.
    idx += ["## Tabelas",
            "| Tabela | Modo | Medidas | Colunas | Tipo de partição | Detalhe | Fonte TMDL |",
            "|---|---|---|---|---|---|---|"]
    for t in sorted(real_tables, key=lambda x: x["name"].lower()):
        detail = f"tables/{slug(t['name'])}.md"
        idx.append(f"| {t['name']} | {t['mode'] or '—'} | {len(t['measures'])} "
                   f"| {len(t['columns'])} | {sql_status(t)} | [{detail}]({detail}) "
                   f"| `{rel(t['file'], root)}` |")
    idx += ["\n## Outras categorias",
            "- [measures/INDEX.md](measures/INDEX.md) — toda medida → arquivo:linha",
            "- [relationships.md](relationships.md) — relacionamentos de negócio",
            "- [sources.md](sources.md) — queries Databricks (tabelas + expressões)",
            "- [objects.md](objects.md) — hierarquias, colunas calculadas, roles, perspectivas, calc groups",
            "- [report.md](report.md) — páginas e visuais (PBIR)"]
    (out / "INDEX.md").write_text("\n".join(idx) + "\n", encoding="utf-8")

    # ---- 1 arquivo por tabela (só reais) ----
    for t in real_tables:
        lines = [f"# {t['name']}",
                 f"\n- Fonte TMDL: `{rel(t['file'], root)}`",
                 f"- Modo de armazenamento: {t['mode'] or '—'}",
                 f"- Tipo de partição: {sql_status(t)}\n"]
        if t["sql"]:
            lines += [f"## Query Databricks (via {t['sql_method']})", "```sql", t["sql"], "```\n"]
        elif t["dax_body"]:
            lines += ["## Tabela calculada (corpo DAX)", "```dax", t["dax_body"], "```\n"]
        elif t["ptype"] == "inline_enter_data":
            lines += ["> Dados inline (enter data) — sem query externa.\n"]
        elif t["ptype"] == "measures_table":
            lines += ["> Tabela de medidas — sem partição de dados.\n"]
        elif t["m_code"]:
            lines += ["## Partição (M)", "```powerquery", t["m_code"], "```\n"]
        else:
            lines += ["> Sem partição com query detectada.\n"]
        if t["measures"]:
            lines += ["## Medidas", "| Medida | Linha |", "|---|---|"]
            lines += [f"| {n} | {ln} |" for n, ln in t["measures"]]
            lines.append("")
        if t["calc_columns"]:
            lines += ["## Colunas calculadas", "| Coluna | Linha |", "|---|---|"]
            lines += [f"| {n} | {ln} |" for n, ln in t["calc_columns"]]
            lines.append("")
        if t["hierarchies"]:
            lines += ["## Hierarquias", "| Hierarquia | Linha |", "|---|---|"]
            lines += [f"| {n} | {ln} |" for n, ln in t["hierarchies"]]
            lines.append("")
        if t["columns"]:
            lines += ["## Colunas", ", ".join(f"`{c}`" for c in t["columns"]), ""]
        (out / "tables" / f"{slug(t['name'])}.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    # ---- measures/INDEX.md ----
    ml = ["# Medidas — localizador", f"\n> {total_measures} medidas. "
          "Vá direto ao arquivo:linha indicado para editar.\n",
          "| Medida | Tabela | Fonte TMDL:linha |", "|---|---|---|"]
    for t in sorted(real_tables, key=lambda x: x["name"].lower()):
        for n, ln in sorted(t["measures"]):
            ml.append(f"| {n} | {t['name']} | `{rel(t['file'], root)}:{ln}` |")
    (out / "measures" / "INDEX.md").write_text("\n".join(ml) + "\n", encoding="utf-8")

    # ---- relationships.md (só de negócio; auto date/time é ignorado) ----
    rl = ["# Relacionamentos de negócio",
          f"\n- Fonte: `{rel(dfn/'relationships.tmdl', root)}`",
          f"- Exibindo {len(real_rels)} relacionamentos reais "
          f"(relacionamentos de tabelas auto date/time são ignorados).\n",
          "| De | Para | Cardinalidade | Cross-filter | Ativo |", "|---|---|---|---|---|"]
    for r in real_rels:
        rl.append(f"| {r['from']} | {r['to']} | {r['cardinality']} "
                  f"| {r['cross']} | {'sim' if r['active'] else 'não'} |")
    (out / "relationships.md").write_text("\n".join(rl) + "\n", encoding="utf-8")

    # ---- sources.md (tabelas + expressões, com SQL) ----
    sl = ["# Fontes de dados (queries Databricks)",
          f"\n- Expressões/parâmetros compartilhados: `{rel(dfn/'expressions.tmdl', root)}`\n",
          "## Query por tabela", "| Tabela | Modo | Status SQL | Detalhe |", "|---|---|---|---|"]
    for t in sorted(real_tables, key=lambda x: x["name"].lower()):
        d = f"tables/{slug(t['name'])}.md"
        sl.append(f"| {t['name']} | {t['mode'] or '—'} | {sql_status(t)} | [{d}]({d}) |")
    sl.append("")
    if exprs:
        sl += ["## Expressões compartilhadas", "| Nome | Linha | SQL |", "|---|---|---|"]
        for e in exprs:
            has = "SELECT extraído" if e["sql"] else "—"
            sl.append(f"| {e['name']} | {e['line']} | {has} |")
        sl.append("")
        for e in exprs:
            if e["sql"]:
                sl += [f"### {e['name']} (via {e['sql_method']})", "```sql", e["sql"], "```\n"]
    (out / "sources.md").write_text("\n".join(sl) + "\n", encoding="utf-8")

    # ---- objects.md (hierarquias, calc cols, roles, perspectivas, calc groups, field params) ----
    ob = ["# Outros objetos do modelo", ""]

    def section(title, rows, header):
        ob.append(f"## {title}")
        if not rows:
            ob.append("> 0 encontrados.\n")
            return
        ob.append("| " + " | ".join(header) + " |")
        ob.append("|" + "|".join(["---"] * len(header)) + "|")
        ob.extend(rows)
        ob.append("")

    hier_rows = [f"| {n} | {t['name']} | `{rel(t['file'], root)}:{ln}` |"
                 for t in real_tables for n, ln in t["hierarchies"]]
    section("Hierarquias", hier_rows, ["Hierarquia", "Tabela", "Fonte:linha"])
    cc_rows = [f"| {n} | {t['name']} | `{rel(t['file'], root)}:{ln}` |"
               for t in real_tables for n, ln in t["calc_columns"]]
    section("Colunas calculadas", cc_rows, ["Coluna", "Tabela", "Fonte:linha"])
    cg_rows = [f"| {c['name']} | {', '.join(c['items']) or '—'} | `{rel(c['file'], root)}` |"
               for c in calc_groups]
    section("Grupos de cálculo", cg_rows, ["Tabela", "Itens", "Fonte"])
    role_rows = [f"| {r['name']} | {r['filters']} | `{rel(r['file'], root)}` |" for r in roles]
    section("Roles (RLS)", role_rows, ["Role", "Filtros de tabela", "Fonte"])
    persp_rows = [f"| {p['name']} | `{rel(p['file'], root)}` |" for p in perspectives]
    section("Perspectivas", persp_rows, ["Perspectiva", "Fonte"])
    fp_rows = [f"| {p['name']} | `{rel(p['file'], root)}` |" for p in field_params]
    section("Parâmetros de campo", fp_rows, ["Tabela", "Fonte"])
    (out / "objects.md").write_text("\n".join(ob) + "\n", encoding="utf-8")

    # ---- report.md ----
    if rep:
        pl = [f"# Relatório — {rep.name}", ""]
        if not pages:
            pl.append("> Formato legado (report.json) ou sem páginas PBIR detectadas.\n")
        for p in pages:
            pl.append(f"## {p['name']}")
            pl.append(f"- Fonte: `{rel(p['file'], root)}`")
            if p["visuals"]:
                pl += ["", "| Tipo de visual | Fonte |", "|---|---|"]
                pl += [f"| {v['type']} | `{rel(v['file'], root)}` |" for v in p["visuals"]]
            pl.append("")
        (out / "report.md").write_text("\n".join(pl) + "\n", encoding="utf-8")

    return out


def slug(name: str) -> str:
    return re.sub(r"[^\w\-]+", "_", name).strip("_") or "tabela"

# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="Projeto.pbip, pasta raiz, ou *.SemanticModel")
    ap.add_argument("--out", default="_index", help="pasta de saída (relativa à raiz)")
    args = ap.parse_args()

    target = Path(args.target).expanduser().resolve()
    root, sem, rep = resolve_paths(target)
    dfn = definition_dir(sem)

    tables = [parse_table_file(f) for f in sorted((dfn / "tables").glob("*.tmdl"))]
    rels = parse_relationships(dfn / "relationships.tmdl")
    exprs = parse_expressions(dfn / "expressions.tmdl")
    pages = parse_report(rep) if rep else []
    roles = parse_roles(dfn)
    perspectives = list_dir_objects(dfn, "perspectives", "perspective")
    calc_groups = find_calc_groups(tables)
    field_params = [t for t in tables
                    if t["file"].read_text(encoding="utf-8-sig").find("extendedProperty ParameterMetadata") != -1]

    out = write_index(root, sem, rep, args.out, tables, rels, exprs, pages,
                      roles, perspectives, field_params, calc_groups)

    real = [t for t in tables if not t["is_auto_date"]]
    tm = sum(len(t["measures"]) for t in real)
    real_rels = [r for r in rels if not r["auto_date"]]
    print(f"OK  {len(real)} tabelas, {tm} medidas, {len(real_rels)} relacionamentos, "
          f"{len(pages)} paginas  ({len(tables)-len(real)} auto date/time ignoradas)")
    print(f"Indice escrito em: {out}")


if __name__ == "__main__":
    # stdout em UTF-8 no Windows (evita mojibake no console)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
