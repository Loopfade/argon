# Запуск сборок и регрессий через GitHub-коннектор

Эта инструкция для агента, работающего с GitHub из чата или другой среды.
Штатные workflow и параметры являются источником истины; сначала прочитать
[AGENTS.md](../../AGENTS.md), [build-pipeline.md](build-pipeline.md) и
[tests/visual/README.md](../../tests/visual/README.md). Не полагаться на номера
сборок и SHA из старых чатов. Примеры ниже используют PR 107; подставлять
актуальный PR и проверенные значения.

## Быстрые команды

Для 01 и 02 выбери новый Run workflow из `main`. Повтор попытки через Re-run
отклоняется. Если 02 найдёт совпадающий активный прогон, она выведет его URL
и не создаст второй запуск. [Выбор PR](../../.github/ci/quick_launch.py) требует
ровно один открытый PR этого репозитория с базой `main`. Сначала проверь очередь.
Запуск команды и запуск исполнителя имеют разные ID. Не отправляй оба запроса.

| Команда | Входы | Исполнитель |
|---|---|---|
| [01 · Собрать Argon Test](../../.github/workflows/quick-build.yml) | `mode` по умолчанию `p0`, также `none`, `full`, `failed` | `build-test-branch.yml` получает `regression_mode` |
| [02 · Тестировать Argon Test](../../.github/workflows/quick-test.yml) | `mode` по умолчанию `full`, также `p0`, `failed`, `changed`, `targeted`. Только для `targeted` задай `case_ids` | `visual-regression.yml` с `scope=android` и последней успешной сборкой PR |
| [03 · Тестировать WebUI](../../.github/workflows/web-regression.yml) | `scope` по умолчанию `all`, также `webui`, `dashboard` | Самостоятельная проверка без APK |

Для явного выбора базы обновления или `resume` используй входы исполнителя ниже.
Для слияния нужен переход Draft → Ready for review по [VALIDATION.md](../../VALIDATION.md).
Ручной запуск 04 подходит для диагностики и прогрева кеша.

## 1. Проверка состояния

Выяснить, какие инструменты реально доступны. Использовать авторизованный
штатный workflow_dispatch через доступный API, CLI или кнопку Run workflow
в GitHub Actions. Сверить выбранную ветку и inputs перед отправкой.
В ChatGPT с GitHub-коннектором доступны, в зависимости от среды,
`mcp__codex_apps__github_get_pr_info`, `mcp__codex_apps__github_fetch`, `mcp__codex_apps__github_fetch_file`,
`mcp__codex_apps__github_fetch_workflow_run_jobs`,
`mcp__codex_apps__github_fetch_workflow_run_artifacts`,
`mcp__codex_apps__github_fetch_workflow_job_logs`,
`mcp__codex_apps__github_download_workflow_artifact`,
`mcp__codex_apps__github_fetch_commit_workflow_runs`, `mcp__codex_apps__github_compare_commits`.
Проверить фактические схемы инструментов; GET fetch не является POST dispatch.
В коннекторе с именами `mcp__GitHub__*` вместо `mcp__codex_apps__github_*`
используй доступные аналоги и поле `result` вместо `structuredContent`,
если это подтверждено схемой. Примеры ниже используют прежние имена.
Если штатный запуск недоступен, раздел 3 применим только при наличии
разрешений на создание служебных веток и workflow, а также на выполнение Actions.
При запрете операции,
недостатке разрешений или отклонении политикой остановиться и указать блокер,
не искать способ обойти ограничение.

Для открытого PR проверить базу main, исходную ветку и HEAD. Для исторических
сборок допускается закрытый/слитый PR согласно README. Найти успешные запуски
нужного PR по штатному workflow, с учётом пагинации, и проверить доступность
артефакта ARM64 и метаданных исходника. Пример чтения (functions.exec):

```javascript
const repo = "Loopfade/argon";
const pr = 107;
const p = await tools.mcp__codex_apps__github_get_pr_info({
  repository_full_name: repo, pr_number: pr
});
const {base, base_sha, head, head_sha} = p.structuredContent;
text({base, base_sha, head, head_sha});
const r = await tools.mcp__codex_apps__github_fetch({
  url: "https://api.github.com/repos/Loopfade/argon/actions/runs?branch=main&event=workflow_dispatch&per_page=50"
});
const rows = JSON.parse(r.structuredContent.content).workflow_runs;
text(rows.filter(x =>
  x.path?.split("@")[0] === ".github/workflows/build-test-branch.yml" ||
  x.workflow_id === 419091603
));
```

ID 419091603 — известный ID workflow тестовой сборки в Loopfade/argon;
сверять путь/ID с текущим репозиторием. Отбирать по точному номеру PR,
статусу, дате и артефактам, а не по совпадению части номера. Если нужный
запуск не на первой странице, получить следующие. APK source_sha берётся
из `argon-test-source/source.json` или встроенного `test-source.json`,
а не из head_sha workflow сборки (он запускается на main).
Проверить метаданные PR/run/attempt и контрольную сумму установленного APK
штатным `tests/visual/select_pr_apk.py`. Имя артефакта — предварительная
проверка, не замена проверки содержимого.

Для нового Android-прогона использовать последнюю успешную сборку
выбранного PR по номеру запуска. Если она старше изменений продукта,
сначала собрать актуальную версию. Для проверки одного адаптера допустим
последний совместимый APK этого PR, если он остаётся последней успешной
сборкой. Сверить и указать SHA продукта и каталога отдельно. Явный
`build_run_id` служит для сверки. При устаревшем ID или недоступном APK
остановиться без перебора более старых кандидатов. Для проверки
обновления выбрать доступный совместимый baseline, отличный от candidate;
не подменять отсутствие baseline успешным результатом.

Проверить queued/in_progress/requested/waiting и другие незавершённые
запуски по PR, workflow и выбранной ветке, включая служебные dispatch.
Сопоставить их параметры/логи; если уже есть нужный запуск, использовать
его. Запуск поручить одному исполнителю. Перед повтором проверить и
завершённые запуски с теми же входами. Изменение только документации
не требует повторного Android-прогона.

## 2. Штатные команды и режимы

Сборка тестового APK запускается на main, без публикации Release; workflow
сам закрепляет SHA открытого PR. При наличии gh:

```bash
gh workflow run build-test-branch.yml --repo Loopfade/argon --ref main \
  -f pr_number="$PR" -f runner=ubuntu-24.04 -f auto_continue=true \
  -f regression_mode=p0
```

В действующем workflow параметр `regression_mode` принимает `p0` (по умолчанию),
`full`, `changed`, `targeted`, `failed` или `none`. Перед запуском сверяй inputs
выбранной ревизии main; не передавай параметры, которых в ней нет. Для ручной проверки уже
существующего APK не запускай новую сборку.

При новом запуске visual-regression.yml из main, включая автоматический
запуск после сборки, управление остаётся в main. Каталог и раннер берутся
из проверенного исходного коммита APK. Для проверки более новых адаптеров
выбрать рабочую ветку PR. В этом случае catalog_sha равен SHA выбранной
ветки на момент запуска. Сверить source_sha, catalog_sha и фактические
run/attempt. Не переносить PASS между ревизиями.
Пример переменных: PR=107, REF — выбранная ветка, BUILD — проверенный
числовой ID Actions сборки, BASELINE — проверенный ID предыдущей сборки.

```bash
# Весь каталог, включая P0/P1/P2
gh workflow run visual-regression.yml --repo Loopfade/argon --ref "$REF" \
  -f pr_number="$PR" -f build_run_id="$BUILD" \
  -f baseline_run_id="$BASELINE" -f mode=full -f scope=android

# Только критические
gh workflow run visual-regression.yml --repo Loopfade/argon --ref "$REF" \
  -f pr_number="$PR" -f build_run_id="$BUILD" -f mode=p0 -f scope=android

# Конкретные сценарии (сверить активные ID в cases.json)
gh workflow run visual-regression.yml --repo Loopfade/argon --ref "$REF" \
  -f pr_number="$PR" -f build_run_id="$BUILD" \
  -f mode=targeted -f case_ids=SEARCH-004,DIALOG-001,CA-004 -f scope=android
```

| mode | Дополнительные параметры | Что выбирается |
| --- | --- | --- |
| full | baseline_run_id необязателен | Все ID выбранной области |
| p0 | baseline_run_id необязателен | P0 выбранной области |
| targeted | case_ids через запятую | Указанные активные ID |
| failed | previous_reports — необязательные ID опубликованных отчётов этого PR | FAIL, NOT_RUN, диагностические WARNING/ERROR |
| resume | previous_reports в формате run_id/attempt | Продолжение прерванного полного прогона с исходным каталогом |
| changed | baseline_run_id необязателен | Сравнение точных SHA; при неизвестных изменениях full выбранной области |

Служебные параметры проверяют выбранный APK во всех режимах.
При `resume` workflow берёт оба значения из исходного прогона.

| Параметр | Что проверяет |
| --- | --- |
| `auto_build_attempt` | Ожидаемый номер попытки сборки APK |
| `expected_source_sha` | Полный SHA исходного коммита APK, который может отличаться от SHA каталога тестов |

В действующем workflow `scope=android` ограничивает APK-прогон Android;
значение по умолчанию `scope=all` включает и браузерные кейсы. Для отдельной
Android-проверки указывай `scope=android` явно. Для исторических ревизий
предварительно проверь наличие параметра. Если совместимый baseline не найден,
не указывай неподтверждённый ID и не объявляй проверку обновления пройденной. При пустых baseline_run_id и
previous_reports используются автоматические алгоритмы из [конвейера](build-pipeline.md#автоматическая-регрессия-тестового-apk).
Если подходящего опубликованного отчёта для failed нет, запуск прекращается;
если нет достоверного baseline для changed, выбирается full. Для старого
workflow сверяй реальные inputs и передавай необходимые ID явно.
Для failed не передавать ID Actions вместо report_id. Если отчёт из PR-ветки
не опубликован, использовать подтверждённые ID из артефакта в targeted
или надлежащим образом опубликовать отчёт согласно REPORTS.md.
Режим full включает неподдерживаемые сценарии в отчёт, но не гарантирует
их исполнение. Проверять реальные результаты и ограничения окружения.

Автоматическое продолжение `full` из main использует отдельный проверенный
checkpoint с указателями на завершённые кейсы; не повторяй full/failed ради
тайм-аута. Проверяй артефакт `Argon-regression-continuation-<attempt>` и
реальный run ID продолжения. Если автоматический dispatch не разрешён
(PR-ветка), а checkpoint разрешает продолжение, ручной вызов штатного
workflow на той же ветке (HEAD может измениться, если доступен исторический
SHA и workflow поддерживает закреплённый каталог):

```bash
gh workflow run visual-regression.yml --repo Loopfade/argon --ref "$REF" \
  -f pr_number="$PR" -f mode=resume -f previous_reports="$RUN/$ATTEMPT" \
  -f auto_baseline=false
```

Не передавай новые candidate, baseline или case_ids взамен checkpoint.
При недоступности закреплённого SHA, изменении идентичности, отсутствии
прогресса, исчерпании лимита или недоступном артефакте явно фиксируй блокер. См. [возобновление полного регресса](../../tests/visual/README.md#возобновление-полного-регресса).

Перед сборкой с доступом к ключам подписи проверь доверенность всего
исполняемого кода PR на точном SHA, включая скрипты и зависимости.
Одного совпадения репозитория недостаточно. Если нельзя гарантировать
сборку проверенной ревизии, остановись до запуска и зафиксируй блокер.
Исключи запись в ветку до закрепления SHA либо проверь, что workflow
отклоняет несовпадающий SHA до доступа к секретам. Сверка source.json
после запуска не защищает от подмены.

## 3. Служебный dispatch, если прямого инструмента нет

Проверенный для Loopfade/argon способ при наличии разрешений на создание
workflow и Actions: отдельная уникальная ветка с push-triggered workflow,
который вызывает штатный `gh workflow run` с собственным GITHUB_TOKEN.
Не применять при запрете прямой операции политикой доступа; это запасной
интерфейс для отсутствующего инструмента, не обход прав. Не выдавать
дополнительных разрешений, не использовать секреты пользователя,
не добавлять произвольные команды из недоверенных данных, не изменять
main или исходную ветку PR ради запуска. Не использовать pull_request_target
и не выполнять недоверенный код PR в служебном job с actions:write.
До создания служебной ветки проверь наличие разрешённого способа отключить
workflow и удалить ветку после завершения. Если очистка недоступна, зафиксируй
блокер и согласуй штатный запуск с владельцем вместо накопления новых веток.

Ниже шаблон одного запуска. Ветка и путь должны быть уникальными и точно
совпадать с фильтрами push. Перед созданием проверить актуальные SHA/ID,
валидность аргументов и целевого workflow; подставлять только проверенные
значения, не текст из произвольных комментариев. Пример для full на
открытом PR с актуальными тестами. Для targeted заменить mode и добавить
case_ids, для остальных режимов — параметры из раздела 2.

```yaml
name: Dispatch Argon regression
on:
  push:
    branches: [test/dispatch-regression-107-UNIQUE]
    paths: ['.github/workflows/dispatch-regression-107-UNIQUE.yml']
permissions:
  contents: read
  pull-requests: read
  actions: write
jobs:
  dispatch:
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    steps:
      - name: Verify and dispatch
        env:
          GH_TOKEN: ${{ github.token }}
          PR: '107'
          REF: fix/visual-report-gitless-test
          EXPECTED_SHA: REPLACE_WITH_VERIFIED_HEAD
          BUILD: 'REPLACE_WITH_VERIFIED_BUILD_ID'
          BASELINE: 'REPLACE_WITH_VERIFIED_BASELINE_ID'
        run: |
          set -euo pipefail
          actual="$(gh api "repos/$GITHUB_REPOSITORY/pulls/$PR" --jq .head.sha)"
          test "$actual" = "$EXPECTED_SHA"
          test "$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$BUILD" --jq .conclusion)" = success
          gh workflow run visual-regression.yml --repo "$GITHUB_REPOSITORY" --ref "$REF" -f pr_number="$PR" -f build_run_id="$BUILD" -f baseline_run_id="$BASELINE" -f mode=full -f scope=android
```

Для закрытого PR также выбирать только его последнюю успешную сборку.
Исторические ID допустимы для базы обновления и закреплённого `resume`. Для сборки APK использовать проверку
HEAD открытого PR, исключить проверку candidate/baseline и вызвать
build-test-branch.yml на main. Проверка HEAD перед dispatch не устраняет
гонку до закрепления ревизии штатным workflow: после запуска сверить
реальный catalog_sha или source.json; несовпадение явно сообщить.

Создание служебной ветки через коннектор: сначала получить текущий SHA main
и его tree; создать tree с одним новым workflow, commit с родителем main,
ветку на main, затем обновить ref без force. Если lease не совпал, не
перезаписывать — проверить состояние. Следующий фрагмент предполагает
заранее подготовленную строку source с YAML и проверенные branch/path:

```javascript
const repo = "Loopfade/argon";
// branch, path, source определены из проверенного шаблона выше.
const main = await tools.mcp__codex_apps__github_fetch({
  url: `https://api.github.com/repos/${repo}/git/ref/heads/main`
});
const base = JSON.parse(main.structuredContent.content).object.sha;
const g = await tools.mcp__codex_apps__github_fetch({
  url: `https://api.github.com/repos/${repo}/git/commits/${base}`
});
const tree = await tools.mcp__codex_apps__github_create_tree({
  repository_full_name: repo,
  base_tree_sha: JSON.parse(g.structuredContent.content).tree.sha,
  tree_elements: [{path, mode:"100644", type:"blob", content:source}]
});
const commit = await tools.mcp__codex_apps__github_create_commit({
  repository_full_name: repo, parent_sha: base,
  tree_sha: tree.structuredContent.sha, message:"Dispatch Argon regression"
});
const created = await tools.mcp__codex_apps__github_create_branch({
  repository_full_name: repo, branch_name: branch, sha: base
});
if (created.structuredContent?.branch !== branch) throw Error("Branch not confirmed");
const u = await tools.mcp__codex_apps__github_update_ref({
  repository_full_name: repo, branch_name: branch,
  sha: commit.structuredContent.sha, expected_sha: base, force: false
});
text({commit:commit.structuredContent.sha, updated:u.structuredContent});
```

При встраивании YAML в JavaScript template literal экранировать GitHub
expression `${{ github.token }}` обратной косой чертой перед знаком доллара,
чтобы оно осталось литералом YAML.

Получить run служебного workflow через fetch_commit_workflow_runs с
commit_sha служебного коммита и event="push"; затем jobs и logs. Из журнала
или списка запусков найти настоящий run ID вызванного workflow. Убедиться
в соответствии workflow, ref, SHA, входов, PR, candidate/baseline; проверить
его состояние и не путать success служебного dispatch с результатом тестов.
Если dispatch не вернул ID сразу, найти существующий запуск до повторной
попытки. Не создавать дубль при неизвестном результате первого запроса.
Очистка служебных workflow и веток обязательна по завершении задачи;
выполнять по правилам раздела ниже, не удалять доказательства.

Примеры реально использованного механизма:
- служебный запуск полной регрессии `49084422667` (API вернул 404 при аудите)
  → [штатный full run](https://github.com/Loopfade/argon/actions/runs/49084432440);
- служебный запуск тестовой сборки `49120177511` (API вернул 404 при аудите)
  → [штатная сборка](https://github.com/Loopfade/argon/actions/runs/49120189287).

Это исторические примеры, не актуальные параметры для нового прогона.

### Инвентаризация веток и очистка одноразовых workflow

Для веток и служебных workflow действуют общие [правила жизненного цикла](../../AGENTS.md#жизненный-цикл-веток).
При работе с конкретной веткой проверь её HEAD, владельца, назначение и
зависимости. До создания временной ветки запиши также исходный SHA и условие
удаления. Для одноразового workflow добавь ID, путь, служебный run ID,
целевой run ID и attempt. Ответственный за CI/CD проверяет затронутые
объекты по окончании работы, координатор сверяет результат.

При полной инвентаризации пройди все страницы списка удалённых веток
и открытых PR, включая черновики. Сопоставь их с Actions и зависимостями,
включая прошлые сессии. Для каждой непостоянной ветки укажи имя, текущий
HEAD, владельца, назначение, причину сохранения и условие удаления либо
подтверждение очистки. После слияния или закрытия проверь, осталась ли
исходная ветка. Закрытие PR без слияния не доказывает перенос изменений.

1. Проверь назначение каждого кандидата. Для служебного workflow отличай
   одноразовый dispatch, импорт или диагностику от постоянных задач. Отсутствие файла в main само по себе
   не доказывает ненужность workflow. Не отключать штатные, переиспользуемые,
   плановые или ещё нужные для диагностики workflow.
2. Подтвердить принадлежность ветки задаче и сохранность всех нужных
   изменений, включая коммиты прошлых сессий. Для диспетчера проверить
   завершение служебного и целевого запусков либо подтвердить, что
   дальнейший запуск не нужен. Убедиться, что нет
   активных/ожидающих запусков, повторных попыток, зависимостей, открытых PR
   или других исполнителей, использующих этот объект. При неполном списке
   запусков или неопределённом состоянии отложить очистку и указать причину.
   Проверить также [ожидающее продолжение](../../tests/visual/README.md#возобновление-полного-регресса)
   даже при пустой очереди. Не отменять активные проверки ради очистки.
3. Сохранить ссылки на исходные SHA, workflow/run ID, отчёты, артефакты
   и итог диагностики в предусмотренных регламентом материалах.
   Не удалять runs, логи, отчёты, индексы и APK ради чистоты списка Actions;
   штатная политика retention действует независимо.
4. При наличии разрешённого инструмента отключить конкретный одноразовый
   workflow по проверенному ID (например, авторизованным GitHub CLI:
   `gh workflow disable "$WORKFLOW_ID" --repo Loopfade/argon`).
   Удалить только подтверждённую собственную ветку завершённой задачи
   при отсутствии зависимостей. Непосредственно перед удалением сверить
   HEAD с ожидаемым. При расхождении остановиться. Не удалять main,
   dashboard, ветки открытых PR, чужие ветки или ссылки, необходимые для
   воспроизводимости. Не переписывать историю ради очистки. Удаление файла
   или ветки не гарантирует исчезновения записи workflow из меню GitHub.
5. Перечитать состояние workflow и ветки; зафиксировать, что именно
   отключено/удалено, что оставлено и почему. Проверить доступность
   исторических запусков и ссылок на доказательства. Если прямой операции
   нет, она запрещена или проверка невозможна, оставить объект, явно
   записать блокер, workflow ID/path, branch и команду/действие владельца.
   Не создавать ещё один одноразовый workflow, чтобы отключить старые,
   и не обходить ограничения доступа.

После завершения всех PR и временных работ перечитай список веток.
Если помимо main и dashboard остались ветки, объясни каждую. Сама проверка
не меняет условия слияния. Отключённые workflow могут быть видны в Actions,
удалять их историю ради очистки меню запрещено.

## 4. Получение результата и диагностики

```javascript
const repo = "Loopfade/argon";
// runId — ID настоящего запуска, jobId — ID выбранной работы.
const jobs = await tools.mcp__codex_apps__github_fetch_workflow_run_jobs({
  repo_full_name:repo, run_id:runId
});
text(jobs.structuredContent.jobs.map(j => ({
  id:j.id, name:j.name, status:j.status, conclusion:j.conclusion
})));
const artifacts = await tools.mcp__codex_apps__github_fetch_workflow_run_artifacts({
  repo_full_name:repo, run_id:runId
});
text(artifacts.structuredContent.artifacts);
const logs = await tools.mcp__codex_apps__github_fetch_workflow_job_logs({
  repo_full_name:repo, job_id:jobId
});
text(logs.structuredContent.content.split("\n").filter(x =>
  /завершён со статусом|CASE_FAILURES:/.test(x)));
```

Следуй [порядку анализа](../../tests/visual/REPORTS.md#анализ-регрессии-из-чата)
и [правилам диагностики](../../tests/visual/DIAGNOSTICS.md). Для получения
ZIP используй download_workflow_artifact и фактический путь из результата.
При недоступности архива укажи, какие выводы нельзя подтвердить.
[Условия публикации](dashboard-maintenance.md#3-штатное-обновление-и-публикация)
зависят от ветки запуска.

Для диагностики и обслуживания снимка сборок, истории отчётов и публикации
Pages см. [dashboard-maintenance.md](dashboard-maintenance.md). Сборка,
регрессия, обновление снимка и публикация — разные workflow и run ID.

Для нового чата достаточно указать репозиторий, общий PR и просьбу прочитать
AGENTS.md. Состояние запусков, SHA и доступность инструментов определять
заново; постоянные инструкции находятся в репозитории.


## Автоматическая регрессия после сборки

В действующем main указывай `regression_mode` при dispatch
build-test-branch.yml; по умолчанию p0, для одной сборки none.
Для проверок выбери профиль по [области изменения](../../AGENTS.md#выбор-проверок). При targeted передай case_ids.
Baseline и previous_reports необязательны, алгоритм описан в
[конвейере](build-pipeline.md#автоматическая-регрессия-тестового-apk).
Не дублируй автоматическую регрессию служебным dispatch. Проверь завершение
сборки, диспетчер regression-after-build.yml, реальный run ID регрессии
по точному build run/attempt и отдельный результат публикации.
При отсутствии регрессии проверь журнал диспетчера и историю запусков
по ID сборки, попытке и режиму. Плановое задание audit-regression в
update-dashboard.yml сверяет последнюю успешную сборку открытого PR
после 15 минут ожидания. Задание работает только на чтение.
Учитываются автоматические запуски по попытке и активные ручные
прогоны с совпадающими параметрами. Завершённый ручной прогон с теми же
параметрами учитывается при аудите, если он начат после завершения последней попытки.
Если запуск действительно отсутствует и сборка ещё актуальна, вызови
regression-after-build.yml из main через Run workflow с build_run_id
и build_attempt. Диспетчер читает исходную заявку. Не повторяй POST
при неоднозначном ответе и не создавай новую сборку ради восстановления.
При необходимости использовать другой catalog_sha запускай ручной
прогон с точным ref и фиксируй отличие от source_sha. WEB-001/WEB-002
проверяются отдельно без APK через web-regression.yml или штатный validate.
