# TechScope — Registo de Melhorias

Documento de trabalho. Regista o diagnóstico, as decisões tomadas e a lista
priorizada de melhorias para o produto final. 


---

## 1. Contexto — erro `column j."KeywordsStatus" does not exist`

### Sintoma

O scraper `linkedin_keywords.py` falhou com:

```
[LinkedIn Keywords] Erro: column j.KeywordsStatus does not exist
```

### Causa

A coluna `KeywordsStatus` existe no ficheiro de schema
(`data-pipeline/database/migrations/001_initial.sql`) mas não na base de dados
local afetada. O `ensure_schema()` (`data-pipeline/database/postgres.py`)
executa o SQL do ficheiro com `CREATE TABLE IF NOT EXISTS`. Quando a tabela
`Jobs` já existe, o `CREATE TABLE` é ignorado e as colunas novas nunca são
adicionadas. Neste caso concreto faltava também o SQL mais recente na máquina.

### Consequência

O problema não é só o ficheiro desatualizado: o mecanismo de schema **não
suporta alterações** a tabelas existentes. Qualquer coluna futura vai voltar a
originar o mesmo erro em qualquer máquina que não tenha recriado a BD.

### Decisão

Substituir, a médio prazo, o `ensure_schema()` por migrações versionadas com
tabela de controlo (ver item **P1-12**). Enquanto isso, a correção imediata é a
migração idempotente:

```sql
ALTER TABLE "Jobs"
    ADD COLUMN IF NOT EXISTS "KeywordsStatus" VARCHAR(10) DEFAULT NULL;
```

---

## 2. Decisões tomadas

| # | Assunto | Decisão |
|---|---|---|
| D2 | Tendências e Indeed | Esclarecer o utilizador **através de aviso na UI** (ver P0-4). |
| D4 | Falsos positivos nas keywords | Estratégia de regex por contexto + golden set (ver secção 4 e P0-5). |

---

## 3. Melhorias priorizadas

### P0 — Integridade dos dados


#### P0-4 · O Indeed não contribui para nenhuma tendência
- **Problema:** o scraper do Indeed não guarda `DatePosted`, e os controllers
  `DashboardController`, `JobsController` e `TechnologyController` filtram
  `DatePosted != null`. Na prática, todas as análises temporais são
  LinkedIn-only e a lista de vagas recentes esconde as vagas do Indeed.
- **Decisão (D2):** aviso na UI a esclarecer o âmbito temporal dos dados.
- **Nota:** não foi decidido extrair a data do Indeed (ex.: JSON-LD ou texto
  relativo "3 days ago"); fica registado como possível evolução.

#### P0-5 · Falsos positivos na extração de keywords
- **Problema:** `scrapers/keyword_extractor.py` aplica regex por substring
  sobre a descrição inteira (após `casefold()`), gerando falsos positivos:

  | Pattern | Falso positivo real |
  |---|---|
  | `\b(rest)\b` | "the rest of the team" |
  | `\b(go)\b` | "go live", "go to market" |
  | `\b(office)\b` (→ `onsite`) | "Microsoft Office" marcado como presencial |
  | `\b(expert)\b` (→ `senior`) | "expert in SQL" numa vaga júnior |
  | `\b(spring)\b` | estação do ano |

  Além disso, `agile`, `scrum`, `kanban`, `microservices`, `event-driven`,
  `rest` e `soap` estão classificados como `technology`, poluindo quotas,
  relações e o top de tecnologias (a categoria `technology` é a usada em todas
  as análises).
- **Solução proposta:** ver secção 4.

#### P0-6 · Zero testes
- **Problema:** não existe nenhum ficheiro de teste no repositório. O valor do
  produto é a extração de keywords; sem um golden set qualquer afinação é às
  cegas e não há deteção de regressões.
- **Solução proposta:** golden set de ~50–100 descrições reais com resultado
  esperado + `pytest` a comparar com `extract_keywords`. É o passo 1 da
  secção 4.

### P1 — Fiabilidade operacional

#### P1-7 · `execution.json` ambíguo
- **Problema:** `EXECUTION_JSON_PATH = Path("execution.json")` em
  `scrapers/execution_logger.py` é relativo ao *cwd*, pelo que o ficheiro é
  escrito em locais diferentes conforme onde o script é lançado (existem dois
  ficheiros trackeados no git). Além disso `linkedin.py` e `linkedin_keywords.py`
  escrevem no mesmo bloco `"l"`: last-writer-wins, um `success` dos listings
  mascara um `error` das keywords. O docstring menciona `rodarscraper1/2`, que
  já não está implementado. Isto quebra o contrato descrito em
  `web-app/wwwroot/agents-techscope.md`, que o README anuncia como funcionalidade.
- **Solução proposta:** caminho absoluto resolvido a partir do ficheiro; um
  bloco de estado por scraper (listings vs keywords).

#### P1-8 · Não existe agendador
- **Problema:** `ENVIRONMENT.md` descreve um "Agendador Diário" que não existe.
  O LinkedIn usa `f_TPR=r86400` (24h); se um dia falhar sem execução manual,
  essas vagas perdem-se definitivamente.
- **Solução proposta:** cron / Task Scheduler + retry + alerta em falha.

#### P1-9 · Erros não são observáveis
- **Problema:** os scrapers apenas fazem `print` e escrevem um booleano no
  `execution.json`. Sem stack trace, sem contagem por job, sem registo de
  quantos jobs ficaram sem descrição.
- **Solução proposta:** logging estruturado (ficheiro rotativo) + contadores no
  fim de cada execução.

#### P1-11 · App e pipeline podem apontar para BDs diferentes
- **Problema:** `web-app/Program.cs` constrói a connection string apenas a
  partir das variáveis `PG*` e ignora `DATABASE_URL`, enquanto
  `data-pipeline/database/postgres.py` dá prioridade a `DATABASE_URL` (como o
  README descreve).
- **Solução proposta:** usar `DATABASE_URL` como fonte única em ambos os lados.

#### P1-12 · `ensure_schema()` não é um sistema de migração
- **Problema:** ver secção 1.
- **Solução proposta:** migrações numeradas com tabela de controlo (ex.:
  `_migrations`), aplicadas no arranque do pipeline. O ficheiro
  `001_initial.sql` mantém-se, com as alterações passadas a ser migrações
  separadas e idempotentes (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`).

#### P1-22 · 429 no LinkedIn tratado como erro fatal em vez de transitório
- **Problema:** em `data-pipeline/scrapers/linkedin.py` (linhas 94–96), um
  429 ou 500 chama `raise_for_status()` e aborta o run inteiro. Um bloqueio
  temporário na página 5 perde as páginas 6–20; o run seguinte recomeça em
  `start=0`. O `Retry-After` não é lido.
- **Solução proposta:** retry com backoff exponencial + jitter (2–3
  tentativas, a respeitar `Retry-After` se presente). Só se o bloqueio
  persistir é que o run termina com erro (`status=False`). Manter a rotação
  de UA por página e a `Session` atuais.

### P2 — Corretude e performance do dashboard

#### P2-13 · Quotas de mercado matematicamente erradas
- **Problema:** em `Controllers/DashboardController.cs`:
  - `100 * g.Count() / totalJobs` é divisão inteira (perde decimais);
  - o denominador é o total de vagas, incluindo as que não têm keywords, logo
    as quotas nunca somam 100%;
  - `g.Count()` conta linhas de `JobKeywords`, não vagas distintas;
  - o `Take(20)` está comentado em `techMarketShares` — devolve todas as
    tecnologias, e a página cresce sem limite.
- **Solução proposta:** contar vagas distintas por keyword, usar denominador
  correto, converter para decimal antes de dividir e repor o limite.

#### P2-14 · Queries que carregam a tabela toda para memória
- **Problema:** `quantityTech` carrega todas as combinações data×tecnologia
  sem filtro de período; `jobLocations` faz `.ToList()` síncrono dentro de uma
  action `async` (bloqueia threads). Com 10 vagas não se nota; com milhares o
  Index deixa de abrir.
- **Solução proposta:** limitar período/agregação no SQL e usar `ToListAsync`
  com `await`.

#### P2-15 · `ToLower()` nas colunas nas queries de tecnologia
- **Problema:** `Controllers/TechnologyController.cs` compara sempre
  `jk.Keyword.ToLower() == keywordLower`, o que impede o uso de índices. A
  normalização já existe na escrita (`TECH_ALIASES`).
- **Solução proposta:** canonicalizar na escrita e comparar de forma exata,
  com índice em `("Category", "Keyword")`.

#### P2-16 · Filtros sem restrição de `Category`
- **Problema:** `Controllers/JobsController.cs` filtra seniidade e modelo de
  trabalho com `Keywords.Any(k => k.Keyword.Contains(term))`, sem filtrar
  `Category`. Funciona hoje por sorte.
- **Solução proposta:** adicionar `k.Category == "seniority"` /
  `"work_model"` (ou `"work_model"` conforme o valor real).

#### P2-17 · Lista de tecnologias hardcoded no dashboard
- **Problema:** `tecnologiasSelecionadas` em `DashboardController.cs` é uma
  lista fixa de 17 tecnologias. Uma tecnologia nova extraída pelo pipeline
  nunca aparece no gráfico sem alterar C#.
- **Solução proposta:** derivar a lista (top N por volume) de uma query.

### P3 — Produto / UX em falta

#### P3-18 · Sem indicador de confiança dos dados
- **Problema:** o utilizador vê "Spring: 4 vagas" sem saber que a base tem 10
  vagas e 3 localizações.
- **Solução proposta:** mostrar "N vagas analisadas · período X–Y · Z% com
  keywords extraídas" em cada página.

#### P3-19 · Sem estado de frescura dos dados
- **Problema:** o `execution.json` já tem `last_run`, mas não é mostrado.
- **Solução proposta:** rodapé com "dados atualizados em …".

#### P3-20 · Sem export nem API
- **Problema:** o README vende integração com agentes de IA, mas não há
  endpoint nem export CSV/JSON.
- **Solução proposta:** endpoints simples de leitura (JSON/CSV) e/ou export.

#### P3-21 · Comparação entre tecnologias por fazer
- **Problema:** consta no roadmap em aberto e é a funcionalidade que mais
  diferencia o produto face a simples contagens.


### P3 — Higiene de código

| ID | Item | Estado |
|---|---|---|
| H-1 | `postgres.py`: `_confidence_score` e `_technology_is_explicitly_mentioned` são código morto (nunca chamados) | Por fazer |
| H-2 | `keyword_extractor.py`: `EXPERIENCE_PATTERNS` tem dois patterns quase idênticos; o segundo é redundante | Por fazer |
| H-3 | `save_keywords` faz um `INSERT` por keyword — batch não é crítico agora | Por fazer ||
| H-4 | `chrome-profile/` duplicado (raiz e `data-pipeline/scrapers/`), ambos ignorados mas confuso | Por fazer |
| H-5 | `.env` nunca foi commitado (verificado no histórico); a password está apenas em disco | Verificado |

---

## 4. Estratégia para a extração de keywords (P0-5 / P0-6)

O problema tem duas raízes distintas.

### Raiz A — termos ambíguos

Deixar de tratar todos os termos da mesma forma:

1. **Termos inequívocos** (kubernetes, postgresql, react, docker, terraform…):
   continuam a bater por word-boundary, case-insensitive.
2. **Termos ambíguos** (`go`, `rest`, `spring`, `office`, `chef`, `lambda`,
   `swift`, `dart`, `rust`, `rails`…): só contam com sinal de contexto.
   - `spring` → só com `spring boot|spring framework|spring mvc|spring batch`.
   - `go` → só com `golang|goroutine|go developer`, ou `Go` em maiúscula no
     título.
   - `office` → **nunca** vale como `onsite`; modelo de trabalho extrai-se de
     `remote|híbrido|presencial|on-site`.
   - Isto obriga a **não fazer `casefold()` no texto inteiro** antes de
     comparar (hoje `keyword_extractor.py` faz isso e perde a informação de
     maiúsculas).
3. **Negação:** descartar matches numa janela de ~40 caracteres depois de
   `no `, `not `, `without `, `sem `, `não ` (ex.: "No Java required").

### Raiz B — categorias misturadas

`agile`, `scrum`, `kanban`, `microservices`, `event-driven`, `rest`, `soap`
não são tecnologias. Devem passar para categorias próprias (`methodology`,
`architecture`), o que os retira automaticamente das análise que filtram
`Category == "technology"`, sem alterar C#.

### Sequência recomendada

1. Golden set: exportar ~50–100 descrições reais da BD para JSON com as
   keywords esperadas + `pytest` a comparar com `extract_keywords`.
2. Separar `COMMON_TECH_PATTERNS` em inequívocos e ambíguos-com-contexto;
   parar de fazer `casefold()` global.
3. Mover metodologias/arquiteturas para categorias próprias.
4. Janela de negação.
5. Repetir a medição no golden set a cada passo.

---
