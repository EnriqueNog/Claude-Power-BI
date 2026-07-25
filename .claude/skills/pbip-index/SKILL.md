---
name: pbip-index
description: Gera e usa um diretório de índice hierárquico para projetos Power BI .pbip (TMDL + PBIR), minimizando consumo de tokens ao editar modelos semânticos grandes. Use SEMPRE que o usuário for ler, analisar ou EDITAR um modelo semântico Power BI em formato .pbip/TMDL, mencionar tabelas/medidas/relacionamentos/queries Databricks de um modelo, pedir para adicionar medida DAX, renomear coluna, alterar fonte de dados, ou quando um projeto .pbip/.SemanticModel/.tmdl estiver envolvido. Evita carregar o modelo inteiro no contexto.
---

# pbip-index — navegação e edição token-efficient de modelos .pbip/TMDL

## Princípio central
O modelo TMDL já é dividido em um arquivo por objeto. O custo de token só cai se você **ler sob demanda**: consulte o índice (barato) → abra apenas o `.tmdl` relevante → edite → valide. Nunca cole o modelo inteiro no contexto.

O índice é um **artefato derivado**. Nunca edite à mão; regenere. A fonte da verdade é sempre o TMDL/PBIR.

## Setup (uma vez por repositório)
1. Garanta que o modelo está em **TMDL** (pasta `definition/`, não `model.bim`). Se for `model.bim` informe o usuário que deve converter para TMDL salvando o modelo no formato `.pbip` antes de usar a skill.
2. Gere o índice:
   ```bash
   python scripts/generate_index.py <Projeto.pbip>
   ```
   Saída em `_index/` (`INDEX.md` raiz + `tables/*.md` + `measures/INDEX.md` + `relationships.md` + `sources.md` + `report.md`).

## Por sessão
1. Leia **apenas** `_index/INDEX.md` (mapa raiz). NÃO leia o modelo.
2. Para localizar algo, desça na categoria: medida → `_index/measures/INDEX.md`; query/fonte → `_index/sources.md` ou `_index/tables/<tabela>.md`; relacionamento → `_index/relationships.md`; hierarquia/coluna calculada/role/perspectiva/grupo de cálculo → `_index/objects.md`; visual → `_index/report.md`.
3. Cada entrada do índice traz o ponteiro `arquivo:linha`. Use `grep`/leitura de range para abrir só o trecho necessário.

> Tabelas auto date/time (`LocalDateTable_*`/`DateTableTemplate_*`) são **ignoradas por completo** em todas as camadas (não entram em tabelas, relacionamentos nem contagens).

## Tipos de partição (em `INDEX.md` e `sources.md`)
Cada tabela é classificada: `Databricks (NativeQuery)`, `Databricks ([Query=...])`, `tabela calculada (DAX)`, `dados inline (enter data)`, `tabela de medidas`, `navegação M (catálogo)`. Tabelas calculadas têm o **corpo DAX indexado** em `tables/<tabela>.md`.

## Por tarefa
- **Adicionar medida DAX** → ache a tabela no índice → abra só `tables/<tabela>.tmdl` → insira a medida com **corpo DAX 2 níveis de tab mais fundo** que a declaração `measure`; omita `lineageTag` (será gerado).
- **Modificar relacionamento** → edite `relationships.tmdl` (arquivo pequeno).
- **Alterar fonte de dados / query Databricks** → a query está na **partição** do `tables/<tabela>.tmdl`, dentro do M (`Value.NativeQuery(..., "SELECT ...")`). Edite a string SQL ali. Parâmetros compartilhados ficam em `expressions.tmdl`.
- **Renomear coluna/medida** → `grep -rP "\b<NomeAntigo>\b"` em **`.SemanticModel/` E `.Report/`**; corrija DAX, M, relacionamentos, RLS, perspectivas e visuais. Referências não se atualizam sozinhas.
- **Alterar visual** → pasta `.Report/` (PBIR), arquivo apontado em `report.md`. É um conjunto de arquivos separado do modelo.

## Regras de segurança TMDL (críticas)
- **Indentação por TAB** é significante. Propriedade = +1 nível; corpo DAX/M = +2 níveis da declaração. Indentação errada quebra o parse silenciosamente.
- Salve **UTF-8 sem BOM**. BOM causa erro de parse.
- `///` define Description e deve vir colado à declaração; `//` é comentário ignorado.
- **Não copie objetos com `lineageTag`** entre arquivos sem remover o tag (duplica lineage e corrompe).
- Edição em texto **não valida DAX nem integridade referencial** — erro só aparece ao recarregar.

## Validar e commitar (toda sessão)
1. Regenere o índice (`python scripts/generate_index.py <Projeto.pbip>`) para refletir as mudanças.
2. **Reabra o `.pbip` no Power BI Desktop** (carregou limpo = TMDL íntegro) ou compile via Tabular Editor / pbi-tools. 

## Extração de query Databricks — comportamento
O script localiza `Value.NativeQuery(source, "SELECT ...", ...)` e captura o **2º argumento** (a query), respeitando aninhamento de `()[]{}` e aspas, e decodifica escapes M (`#(lf)`, `#(tab)`, `#(cr)`, `""`). Cobre também `[Query="..."]` e `Databricks.Query`, e aplica a mesma extração a `expressions.tmdl` (fontes também moram em expressões compartilhadas). Status reportado em 3 estados: `SELECT extraído` / `partição sem NativeQuery (navegação)` / `NativeQuery presente, não parseado`.
