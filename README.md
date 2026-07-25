# Power BI + Claude Code

Um Kit de Iniciantes para editar modelos semânticos do Power BI com o [Claude Code](https://claude.com/claude-code) **consumindo o mínimo de tokens** e mantendo a **corretude das alterações**.

## Visão geral

O código que roda por trás da interface vive no formato `.pbip`, esse modelo pode ter dezenas de tabelas e centenas de medidas. Jogar o modelo inteiro no contexto do Claude é caro (muitos tokens) e lento. A técnica aqui é simples:

1. Um script Python lê o projeto `.pbip` e gera uma pasta `_index/` — um **mapa hierárquico e leve** do modelo, com ponteiros `arquivo:linha` para cada objeto.
2. O Claude lê **apenas o mapa** para se orientar, desce até o arquivo relevante para a tarefa e abre **só o trecho necessário** do `.tmdl` para editar cirurgicamente.

Em vez de carregar o código completo a cada pergunta, o Claude navega um mapa e modifica só o que precisa. Isso reduz o consumo de tokens absurdamente e permite aplicar **várias mudanças de uma vez** (renomear medidas, corrigir queries, padronizar colunas) numa única passada sobre o código, em vez do ciclo manual "abrir Desktop → achar → editar → publicar → repetir" para cada ajuste.

## Como funciona

```
.pbip  ──►  generate_index.py  ──►  _index/  ──►  Claude edita cirurgicamente
(código        (gera o mapa)      (mapa leve com     (abre só o trecho
 do projeto)                       ponteiros)          apontado pelo mapa)
```

O `_index/` é um **artefato derivado**: nunca é editado à mão. A fonte da verdade é sempre o TMDL/PBIR. Sempre que o modelo muda, o script é executado e o mapa regenerado.

Dois arquivos configuram o método:

| Arquivo | Papel |
|---|---|
| `CLAUDE.md` | Instrui o Claude a **nunca** ler o modelo inteiro, a sempre navegar pelo índice e a respeitar as regras de segurança do TMDL. |
| `.claude/skills/pbip-index/` | A skill que contém o `generate_index.py`. É acionada sempre que um projeto `.pbip` estiver envolvido. |

## Configuração — passo a passo

1. **Salve o relatório como `.pbip`.** No Power BI Desktop: `Arquivo → Salvar como → Procurar neste dispositivo`, e escolha o tipo **Arquivos de projeto do Power BI (`*.pbip`)**. Isso salva os arquivos de código do Powerbi no local.
2. **Copie `CLAUDE.md` e a pasta `.claude/`** deste kit para a **raiz da pasta**, que contém o código do relatório.
3. **Abra o Claude Code** no diretório do projeto. (Dica: Coloque o Claude Code no modo automático)
4. **Utilize o método como quiser:** Peça ao Claude para fazer qualquer modificação no projeto.

Estrutura final esperada na raiz do projeto:

```
MeuDashboard/
├── CLAUDE.md               ← Instruções do Claude
├── .claude/                ← Skill usada pelo Claude 
├── _index/                 ← Mapa gerado pelo script
├── MeuDashboard.pbip
├── MeuDashboard.SemanticModel/
└── MeuDashboard.Report/
```

Depois disso, é só fazer pedidos em linguagem natural: *"adicione a medida X na tabela Y"*, *"altere a query da tabela Z"*, *"renomeie a coluna A para B"*.

## Uso no dia a dia

Em todos os casos o padrão é o mesmo: o Claude abre **apenas** o arquivo apontado pelo índice, nunca a pasta inteira.

| Tarefa | O que o Claude faz |
|---|---|
| Adicionar medida DAX | Consulta `measures/INDEX.md` → abre só o `.tmdl` da tabela-alvo → insere a medida |
| Alterar query da fonte | Consulta `sources.md` → abre só o trecho da partição → edita o `SELECT` |
| Modificar relacionamento | Abre só `relationships.tmdl` |
| Renomear coluna/medida | Faz `grep` em `.SemanticModel/` **e** `.Report/` → corrige DAX, M, relacionamentos, RLS, perspectivas e visuais |
| Alterar visual | Consulta `report.md` → abre o JSON do visual em `.Report/` (PBIR) |

## Estrutura do mapa `_index/`

O Claude lê só o `INDEX.md` raiz para se orientar e desce no arquivo certo pelo ponteiro
`arquivo:linha`.

```
_index/
├── INDEX.md            ← ponto de entrada: resumo + tabela de todas as tabelas
├── relationships.md    ← relacionamentos de negócio entre tabelas
├── sources.md          ← queries por tabela e das expressões compartilhadas (com o SELECT real)
├── objects.md          ← hierarquias, colunas calculadas, roles (RLS), perspectivas, grupos de cálculo, parâmetros de campo
├── report.md           ← páginas e visuais (PBIR)
├── measures/
│   └── INDEX.md         ← todas as medidas com ponteiro arquivo:linha
└── tables/
    └── <tabela>.md      ← por tabela: query/partição, colunas, medidas e DAX de tabela calculada
```

## Nota sobre a fonte de dados (Databricks)

⚠️ **A extração de query hoje assume Databricks.** O script procura os padrões `Value.NativeQuery(source, "SELECT ...")`, `Databricks.Query(...)` e `[Query="..."]` no código M das partições e das expressões compartilhadas para mostrar o `SELECT` real em `sources.md`.

Quem usa **outra fonte** (SQL Server, Snowflake, PostgreSQL, etc.) verá as tabelas indexadas normalmente, mas a extração do SQL pode não reconhecer o conector — nesse caso é preciso **adaptar a função de extração** do script (veja "Como estender / melhorar" abaixo). O resto do índice (tabelas, medidas, relacionamentos, objetos, visuais) funciona independentemente da fonte.

## Limitações

- **A documentação do Claude pode estar desatualizada.** Quando a Microsoft muda a sintaxe do TMDL/PBIR, o Claude pode gerar código que *parece* certo mas falha ao abrir. **Mitigação: sempre reabra o `.pbip` no Power BI Desktop ao fim de cada sessão** — se carregar limpo, o TMDL está íntegro. 
- **O Claude enxerga estrutura, não dados.** Ele lê o código do modelo e do relatório, não os valores. Dá para criar/editar DAX, queries e relacionamentos, mas **não** dá para pedir *"qual o valor da medida X?"* ou *"compare A e B neste visual"*.

## Como estender / melhorar

Este kit é um ponto de partida. Ideias para adaptar ao seu contexto:

- **Outra fonte de dados:** adapte `extract_sql(...)` em `.claude/skills/pbip-index/scripts/generate_index.py` para reconhecer o conector da sua fonte (ex.: `Sql.Database`, `Snowflake.Databases`, `PostgreSQL.Database`). O mecanismo de parsing de argumentos M já existente (`_split_top_args`, `_read_m_string`) pode ser reaproveitado.
- **Convenções próprias de nomenclatura:** se sua equipe adota padrões (prefixos, casing, tabela dedicada de medidas, etc.), você pode adicionar uma verificação ao script que gere um relatório dessas convenções no `_index/` e documentá-las no `CLAUDE.md` para o Claude seguir ao criar/renomear objetos.
- **Novos tipos de objeto no índice:** o script já cobre tabelas, medidas, colunas calculadas, hierarquias, relacionamentos, roles (RLS), perspectivas, grupos de cálculo e parâmetros de campo. Para indexar algo novo, siga o padrão das funções de parsing existentes e acrescente uma seção na geração do índice.

## Regras de segurança TMDL (críticas)

- **Indentação por TAB é significante.** Propriedade = +1 nível; corpo DAX/M = +2 níveis da declaração `measure`/`partition`. Indentação errada quebra o parse silenciosamente.
- **Salve em UTF-8 sem BOM.** BOM causa erro de parse.
- **Não copie objetos com `lineageTag`** entre arquivos sem remover o tag (duplica o lineage e corrompe).
- **Renomear não atualiza referências sozinho.** Faça `grep` em `.SemanticModel/` **e** `.Report/` e corrija DAX, M, relacionamentos, RLS, perspectivas e visuais.
