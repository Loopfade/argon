# Документация Argon

Начальная точка для разработчиков и агентов. Обязательные правила находятся
в [AGENTS.md](../AGENTS.md). Актуальные версии Chromium, Titanium и Vanadium
берутся из [build-lock.json](../build-lock.json), параметры — из действующих
workflow, определения проверок — из [каталога](../tests/visual/cases.json)
и [плана](../tests/visual/plan.json). Документация не заменяет проверку кода.

Для выбора между обязательным CI, автотестами Android и веб-проверками см.
[таблицу запусков](../VALIDATION.md#как-выбрать-проверку). Для разбора готового
прогона начни с [отчётов](../tests/visual/REPORTS.md) и точной попытки Actions.

## Регламенты

| Документ | Ответственный |
| --- | --- |
| [Координация агентов](operations/agent-orchestration.md) | Координатор |
| [Сборочный конвейер](operations/build-pipeline.md) | CI/CD |
| [Операции GitHub MCP](operations/github-mcp-operations.md) | CI/CD |
| [Сопровождение дашборда](operations/dashboard-maintenance.md) | Dashboard Maintainer |

Также см. [обязательные проверки](../VALIDATION.md),
[визуальную регрессию](../tests/visual/README.md),
[формат отчётов](../tests/visual/REPORTS.md) и
[диагностику](../tests/visual/DIAGNOSTICS.md).

## Функциональность

- [Фоновое воспроизведение](features/background-playback.md)
- [Период удаления данных](features/browsing-data-period.md)
- [Тёмные темы](features/dark-themes.md)
- [Выход и очистка](features/exit.md)
- [Переходы в приложения](features/external-navigation.md)
- [Домашняя страница](features/homepage.md)
- [Закрепление панели инструментов](features/toolbar-pinning.md)
- [Закладки на главной](features/homepage-bookmarks.md)
- [User-Agent](features/user-agent.md)

Разработчик отвечает за соответствие реализации, тестировщик — за сценарии
и границы подтверждения. Описания не являются доказательством актуального
прохождения проверок.

## Архив

Сохранённые исторические материалы, не действующие инструкции:

- [Переход на Chromium 156](archive/chromium-156-upgrade.md)
- [Переход на Chromium 158](archive/chromium-158-upgrade.md)
- [Аудит домашней страницы](archive/homepage-ui-audit.md)
- [Исходный README Titanium](archive/README.upstream.md)

Архивные иллюстрации не заменяют доказательства конкретной сборки.

Координатор поддерживает оглавление и проверяет актуальность документации
при передаче PR и после upstream-синхронизации. Профильные исполнители
обновляют свои разделы в том же пакете изменений. Критик проверяет
согласованность, сохранение требований и ссылок. При недоступности
независимых субагентов роли выполняются последовательно с явной отметкой.
