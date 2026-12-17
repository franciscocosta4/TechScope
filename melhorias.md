## Falsos positivos na extração de keywords

`scrapers/keyword_extractor.py` aplica regex por substring sobre a descrição inteira (após `casefold()`), o que gera falsos positivos: `\b(rest)\b` apanha "the rest of the team"; `\b(go)\b` apanha "go live" e "go to market"; `\b(office)\b` (mapeado para `onsite`) apanha "Microsoft Office" e é marcado como presencial; `\b(expert)\b` (mapeado para `senior`) apanha "expert in SQL" numa vaga júnior; `\b(spring)\b` apanha a estação do ano. Além disso, `agile`, `scrum`, `kanban`, `microservices`, `event-driven`, `rest` e `soap` estão classificados como `technology`, poluindo quotas, relações e o top de tecnologias, já que a categoria `technology` é a usada em todas as análises.

O problema tem duas raízes. A primeira são os termos ambíguos: os termos inequívocos (kubernetes, postgresql, react, docker, terraform…) continuam a bater por word-boundary, case-insensitive, mas os termos ambíguos (`go`, `rest`, `spring`, `office`, `chef`, `lambda`, `swift`, `dart`, `rust`, `rails`…) só devem contar com sinal de contexto — `spring` só com `spring boot|spring framework|spring mvc|spring batch`; `go` só com `golang|goroutine|go developer`, ou `Go` em maiúscula no título; `office` nunca vale como `onsite`, e o modelo de trabalho extrai-se de `remote|híbrido|presencial|on-site`. Isto obriga a não fazer `casefold()` no texto inteiro antes de comparar, porque hoje se perde a informação de maiúsculas. Deve também descartar-se matches numa janela de ~40 caracteres depois de `no `, `not `, `without `, `sem ` e `não ` (por exemplo "No Java required").

A segunda raiz são as categorias misturadas: `agile`, `scrum`, `kanban`, `microservices`, `event-driven`, `rest` e `soap` não são tecnologias e devem passar para categorias próprias (`methodology`, `architecture`), o que os retira automaticamente das análises que filtram `Category == "technology"` sem alterar C#.

A solução proposta (D4) segue uma sequência: primeiro exportar ~50–100 descrições reais da base de dados para um golden set em JSON com as keywords esperadas e um `pytest` a comparar com `extract_keywords`; depois separar `COMMON_TECH_PATTERNS` em inequívocos e ambíguos-com-contexto e parar de fazer `casefold()` global; a seguir mover metodologias e arquiteturas para categorias próprias; adicionar a janela de negação; e repetir a medição no golden set a cada passo.

## Zero testes

Não existe nenhum ficheiro de teste no repositório. O valor do produto é a extração de keywords; sem um golden set, qualquer afinação é às cegas e não há deteção de regressões. A solução proposta é um golden set de ~50–100 descrições reais com o resultado esperado e `pytest` a comparar com `extract_keywords`, sendo este o passo 1 da estratégia descrita acima.

## Não existe agendador

`ENVIRONMENT.md` descreve um "Agendador Diário" que não existe. O LinkedIn usa `f_TPR=r86400` (24h), pelo que se um dia falhar sem execução manual essas vagas perdem-se definitivamente. A solução proposta é cron ou Task Scheduler com retry e alerta em falha.

## Erros não são observáveis

Os scrapers apenas fazem `print` e escrevem um booleano no `execution.json`, sem stack trace, sem contagem por job e sem registo de quantos jobs ficaram sem descrição. A solução proposta é logging estruturado (ficheiro rotativo) e contadores no fim de cada execução.

## App e pipeline podem apontar para BDs diferentes

`web-app/Program.cs` constrói a connection string apenas a partir das variáveis `PG*` e ignora `DATABASE_URL`, enquanto `data-pipeline/database/postgres.py` dá prioridade a `DATABASE_URL`, como o README descreve. A solução proposta é usar `DATABASE_URL` como fonte única em ambos os lados.

## `ensure_schema()` não é um sistema de migração

O scraper `linkedin_keywords.py` falhou com `column j.KeywordsStatus does not exist`. A coluna `KeywordsStatus` existe no ficheiro de schema (`data-pipeline/database/migrations/001_initial.sql`) mas não na base de dados local afetada: o `ensure_schema()` (`data-pipeline/database/postgres.py`) executa o SQL do ficheiro com `CREATE TABLE IF NOT EXISTS`, e quando a tabela `Jobs` já existe o `CREATE TABLE` é ignorado e as colunas novas nunca são adicionadas. Neste caso concreto faltava também o SQL mais recente na máquina. O problema não é só o ficheiro desatualizado — o mecanismo de schema não suporta alterações a tabelas existentes, pelo que qualquer coluna futura vai voltar a originar o mesmo erro em qualquer máquina que não tenha recriado a base de dados.

A solução proposta é substituir o `ensure_schema()` por migrações numeradas com tabela de controlo (por exemplo `_migrations`), aplicadas no arranque do pipeline; o `001_initial.sql` mantém-se e as alterações passam a ser migrações separadas e idempotentes (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`). Entretanto, a correção imediata é a migração idempotente `ALTER TABLE "Jobs" ADD COLUMN IF NOT EXISTS "KeywordsStatus" VARCHAR(10) DEFAULT NULL;`.

## 429 no LinkedIn tratado como erro fatal em vez de transitório

Em `data-pipeline/scrapers/linkedin.py` (linhas 94–96), um 429 ou 500 chama `raise_for_status()` e aborta o run inteiro. Um bloqueio temporário na página 5 perde as páginas 6–20 e o run seguinte recomeça em `start=0`. O `Retry-After` não é lido. A solução proposta é retry com backoff exponencial e jitter (2–3 tentativas, a respeitar `Retry-After` se presente), terminando o run com erro (`status=False`) apenas se o bloqueio persistir, mantendo a rotação de UA por página e a `Session` atuais.

## Quotas de mercado matematicamente erradas

Em `Controllers/DashboardController.cs`, `100 * g.Count() / totalJobs` é divisão inteira (perde decimais); o denominador é o total de vagas, incluindo as que não têm keywords, logo as quotas nunca somam 100%; `g.Count()` conta linhas de `JobKeywords` e não vagas distintas; e o `Take(20)` está comentado em `techMarketShares`, devolvendo todas as tecnologias e fazendo a página crescer sem limite. A solução proposta é contar vagas distintas por keyword, usar o denominador correto, converter para decimal antes de dividir e repor o limite.

## Queries que carregam a tabela toda para memória

`quantityTech` carrega todas as combinações data×tecnologia sem filtro de período, e `jobLocations` faz `.ToList()` síncrono dentro de uma action `async`, bloqueando threads. Com 10 vagas não se nota, mas com milhares o índice deixa de abrir. A solução proposta é limitar período/agregação no SQL e usar `ToListAsync` com `await`.

## `ToLower()` nas colunas nas queries de tecnologia

`Controllers/TechnologyController.cs` compara sempre `jk.Keyword.ToLower() == keywordLower`, o que impede o uso de índices; a normalização já existe na escrita (`TECH_ALIASES`). A solução proposta é canonicalizar na escrita e comparar de forma exata, com índice em `("Category", "Keyword")`.

## Filtros sem restrição de `Category`

`Controllers/JobsController.cs` filtra senioridade e modelo de trabalho com `Keywords.Any(k => k.Keyword.Contains(term))`, sem filtrar `Category`, o que funciona hoje por sorte. A solução proposta é adicionar `k.Category == "seniority"` e `k.Category == "work_model"` (conforme o valor real).

## Lista de tecnologias hardcoded no dashboard

`tecnologiasSelecionadas` em `DashboardController.cs` é uma lista fixa de 17 tecnologias, pelo que uma tecnologia nova extraída pelo pipeline nunca aparece no gráfico sem alterar C#. A solução proposta é derivar a lista (top N por volume) a partir de uma query.

## Sem indicador de confiança dos dados

O utilizador vê "Spring: 4 vagas" sem saber que a base tem 10 vagas e 3 localizações. A solução proposta é mostrar "N vagas analisadas · período X–Y · Z% com keywords extraídas" em cada página.

## Sem estado de frescura dos dados

O `execution.json` já tem `last_run`, mas não é mostrado. A solução proposta é um rodapé com "dados atualizados em …".

## Sem export nem API

O README vende integração com agentes de IA, mas não há endpoint nem export CSV/JSON. A solução proposta é disponibilizar endpoints simples de leitura (JSON/CSV) e/ou export.

## Comparação entre tecnologias por fazer

Consta no roadmap em aberto e é a funcionalidade que mais diferencia o produto face a simples contagens.
