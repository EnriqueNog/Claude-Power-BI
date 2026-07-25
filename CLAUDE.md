# Manipulação de modelo semântico Power BI (.pbip / TMDL)

Este repositório é um projeto Power BI no formato `.pbip` (TMDL + PBIR). O objetivo ao
trabalhar aqui é **editar o modelo semântico e o relatório consumindo o mínimo de tokens**
e mantendo a **corretude das alterações**.

## Regra nº 1 — nunca carregue o modelo inteiro
NÃO leia a pasta `*.SemanticModel/` inteira nem despeje arquivos `.tmdl` grandes no contexto.
O modelo já é dividido em um arquivo por objeto. Sempre trabalhe assim:

1. Gere/atualize o índice rodando a skill `pbip-index`:
   ```bash
   python .claude/skills/pbip-index/scripts/generate_index.py <Projeto.pbip>
   ```
2. Leia **apenas** `_index/INDEX.md` (mapa raiz) para se orientar.
3. Desça na categoria certa e use o ponteiro `arquivo:linha`:
   - medida → `_index/measures/INDEX.md`
   - query / fonte de dados → `_index/sources.md` ou `_index/tables/<tabela>.md`
   - relacionamento → `_index/relationships.md`
   - visual / página → `_index/report.md`
4. Abra **só o trecho necessário** do `.tmdl` (use `grep`/leitura por range) e edite.
5. Gere/atualize novamente o índice rodando a skill `pbip-index`.
6. Valide as modificações, se estiver certo conclua a ação, senão volte a edição.

> Tabelas auto date/time (`LocalDateTable_*` / `DateTableTemplate_*`) são ignoradas por completo — não aparecem em nenhuma camada do índice.

## O que a skill já entrega (não são lacunas)
- `_index/objects.md` — hierarquias, colunas calculadas, grupos de cálculo, roles (RLS), perspectivas, parâmetros de campo.
- `_index/sources.md` — SELECT real extraído de partições **e** de `expressions.tmdl`; tipo de partição classificado.

## Onde fica cada coisa
- Medidas e colunas: dentro do arquivo da própria tabela, `*.SemanticModel/definition/tables/<tabela>.tmdl`.
- Query Databricks: na **partição** desse arquivo, no 2º argumento de `Value.NativeQuery(...)`. **Também pode estar em `expressions.tmdl`** (fontes compartilhadas) — `_index/sources.md` mostra o SELECT real extraído de ambos.
- Parâmetros/expressões compartilhadas: `expressions.tmdl`.
- Relacionamentos: `relationships.tmdl`.
- Hierarquias, colunas calculadas, roles (RLS), perspectivas, grupos de cálculo: ver `_index/objects.md`.
- Visuais: pasta `*.Report/` (PBIR) — conjunto de arquivos **separado** do modelo.

## Regras de segurança TMDL (críticas)
- Indentação por **TAB** é significante: propriedade = +1 nível; corpo DAX/M = +2 níveis da declaração `measure`/`partition`. Indentação errada quebra o parse em silêncio.
- Salvar **UTF-8 sem BOM**.
- Não copie objetos com `lineageTag` entre arquivos sem remover o tag (duplica lineage).
- Renomear não atualiza referências sozinho: rode `grep -rP "\b<NomeAntigo>\b"` em **`*.SemanticModel/` E `*.Report/`** e corrija DAX, M, relacionamentos, RLS, perspectivas e visuais. Todas as dependências das alterações feitas devem apontar para a forma atualizada.