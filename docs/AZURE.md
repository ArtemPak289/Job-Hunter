# Этап 7. Job Hunter в Azure for Students

После успешного запуска Mac можно выключить. Работает одна виртуальная машина Ubuntu с Docker, SQLite и отдельным сеансом Telegram. Отклики остаются ручными. Приложение не открывает веб-порт.

**Сначала проверь расходы.** Студенческий кредит ограничен сроком и суммой. Даже при бесплатных часах VM диск, статический IPv4, хранение копий и трафик могут расходовать кредит. Работа весь год за $0 не гарантирована. В [Azure Portal](https://portal.azure.com/) открой Subscriptions → Azure for Students, проверь доступный остаток, срок и Spending limit. Не отключай лимит, не переходи на Pay-As-You-Go и не подключай платные предложения Marketplace. Если исключить расход кредита обязательно, ограничься `--plan` и [локальным запуском](CONNECT_RU.md).

## 1. Подготовь Mac

Дождись слияния [PR #4](https://github.com/ArtemPak289/Job-Hunter/pull/4) и зелёной проверки **push** на [main](https://github.com/ArtemPak289/Job-Hunter/actions/workflows/ci.yml?query=branch%3Amain). Используй папку, где уже настроены личные `.env` и профиль. Сохрани локальные изменения перед сменой ветки. Для входа выбери Azure for Students университетской учётной записи. Понадобятся права на создание ресурсов, назначение роли в группе и управление бюджетом.

```sh
cd ~/Desktop/Job-Hunter
git switch main
git pull --ff-only origin main
uv sync --locked --python 3.12
brew install azure-cli
az login
az account show --query '{name:name, state:state}' -o table
```

Если активна другая подписка, выбери нужную через `az account set --subscription "Azure for Students"`. Для Linux используй установку Azure CLI для своего дистрибутива. Bicep должен быть доступен через Azure CLI. При необходимости выполни `az bicep install`.

В `.env` нужны `BOT_TOKEN`, личный `MY_CHAT_ID` и хотя бы один источник. Для чтения папки Telegram нужны `TG_API_ID`, `TG_API_HASH` и `TG_FOLDER_NAME`. Проверь `PROFILE_PATH` и `FILTERS_PATH`. Для HH и LinkedIn через iCloud выполни [настройку источников](CONNECT_RU.md) командой `uv run --locked python -m scripts.connect_sources --icloud`. Установи `APPLE_MAIL_ENABLED=false` и очисти `ALERT_DIR`. Проверь правило перемещения писем LinkedIn в JobHunter на сервере iCloud.

## 2. Проверь без создания ресурсов

```sh
uv run --locked python -m scripts.azure_deploy --plan
```

- Проверка читает выбранную подписку, сведения о размере VM и существующей группе. Поддерживается только активный студенческий `quotaId` AzureForStudents с `spendingLimit=On`. Неизвестные значения блокируют запуск. Переименование обычной подписки не пройдёт проверку.
- Проверь три признака источников в выводе. Для всех трёх должны быть `Telegram reader=True HH=True iCloud=True`. По умолчанию выбран `westeurope`. Если для студента разрешён другой регион с B1s, добавь одинаковый параметр `--location <код-региона>` к обеим командам проверки и запуска. Проверка списка размеров не гарантирует свободную ёмкость или разрешение региональной политики.
- Для SSH разрешается один публичный IPv4. Скрипт определяет его через HTTPS-запрос к api.ipify.org. Чтобы обойтись без этого запроса, добавь свой `--admin-ip <IPv4>` к обеим командам. VPN или смена внешнего адреса могут прервать SSH.
- Сравни текущие тарифы в [калькуляторе Azure](https://azure.microsoft.com/pricing/calculator/) с остатком кредита. Скрипт не оценивает цены и остаток. Бюджет группы в 8 единиц валюты счёта за месяц отправляет письма при 50%, 90% и 100%. Возможна задержка уведомлений. Сам бюджет ничего не выключает.

## 3. Останови Mac и запусти одну копию

Останови `src.main` через Ctrl+C, если запускал его в терминале. Останови локальный Docker, если он использует тот же токен. Для установленного автозапуска macOS выполни первую команду. Вторая команда начинает создание ресурсов и может расходовать кредит.

```sh
uv run --locked python -m scripts.mac_service stop
uv run --locked python -m scripts.azure_deploy --deploy
```

1. Укажи email для уведомлений Azure. Бюджет создаётся первым в отдельной группе `rg-job-hunter`. При отказе бюджета скрипт не запрашивает создание VM. Проверь группу при любой ошибке после начала создания. Даже частично созданные ресурсы могут расходовать кредит.
2. Дождись завершения установки Ubuntu, Docker и сборки. Создаются Standard_B1s, диск Standard_LRS 32 ГБ, статический IPv4, сеть, закрытый от анонимного чтения контейнер Blob и оповещение Resource Health о недоступности VM. SSH разрешён только по ключу с одного IP. Ключ хранится в `~/.ssh/job-hunter-<идентификатор-подписки>`. Защити Mac и резервную копию ключа. Ключ хоста проверяется через Azure Run Command.
3. Через SSH передаются профиль, фильтры, ограниченный набор настроек и проверенная копия локальной SQLite, если база есть. Существующая база на VM сохраняется. Приватный файл настроек хранится на диске VM с ограниченным доступом. Пользователи с правами администратора VM могут читать его. Модели отключены, письма создаются по шаблонам, перевод Telegram зависит от доступа к API. Файл сеанса с Mac не копируется.
4. При включённом чтении Telegram авторизуйся в интерактивном терминале на VM. Введи номер, одноразовый код и при необходимости пароль только там. Не пересылай их в чат или GitHub. Проверь выбранную папку. Сеанс сохраняется на диске VM.
5. Дождись `Worker healthy. First database backup confirmed.` В Telegram проверь `/menu`, `/status` и `/sources`. При паузе используй `/resume`. Проверка процесса не проверяет право доступа к каждому источнику. Оставь локальную копию выключенной.

## 4. Наблюдение и обслуживание

```sh
uv run --locked python -m scripts.azure_deploy --status
```

Команда обращается к Azure Run Command. Она показывает состояние контейнера, таймеры и время последней подтверждённой выгрузки. Правило SSH менять для проверки не требуется. В Cost Management → Cost analysis выбери группу `rg-job-hunter`. Отдельно проверяй общий остаток в Education. Учитывай потребление других сервисов этой подписки.

| Событие | Действие |
| --- | --- |
| Каждые 5 минут | Проверка heartbeat и SQLite, попытка перезапуска и личное уведомление Telegram при сбое. Если VM недоступна, оповещение Resource Health идёт по email. |
| Каждые 15 минут | VM получает новую версию публичной ветки main. Требуются прямое продолжение истории и успешная проверка push для этого SHA. Сохраняется копия SQLite, собирается образ и проверяется здоровье. При сбое запуска выполняется попытка вернуть предыдущий образ. Обновления приостанавливаются до ручной проверки. |
| Ежедневно в 02:15 UTC | Проверка целостности онлайн-копии SQLite. На VM остаются три последние дневные копии. В Blob действует правило удаления после 7 дней и ещё 7 дней мягкого удаления. |

Защити main от непроверенных изменений. Код из main получает доступ к данным бота после обновления. GitHub Actions не нужны ключи Azure, Telegram или SSH. Новые настройки, файлы обслуживания и изменения Bicep применяет повторный `--deploy`. Если изменился IP, повтори запуск с этого адреса. При изменении ключа хоста сначала проверь личность VM через портал. Повторный запуск снимает блокировку обновлений после успешной проверки.

Для диагностики открой VM → Run command → RunShellScript в Azure. Команды выполняются от root. Не отправляй туда пароли или содержимое настроек.

```sh
/opt/job-hunter/host.sh status
systemctl --failed --no-pager
journalctl -u job-hunter@backup.service -u job-hunter@update.service -n 30 --no-pager
df -h /
```

При первом отказе Blob 403 проверь область роли Storage Blob Data Contributor для системной идентичности VM и дай время правам вступить в силу. Повтори `/opt/job-hunter/host.sh backup`. Если возникла ошибка уже после запуска, проверь `--status` перед возвращением к Mac. Если скрипт не смог включить мониторинг или бюджет, проверь права и разрешённые службы Azure. Не увеличивай размер VM автоматически.

## 5. Восстановление и остановка

В `/var/backups/job-hunter` хранятся дневные снимки и отдельный `before-update.db` после обновления. В Blob, контейнер `snapshots`, попадает только SQLite с вакансиями, письмами и историей. Копии конфигурации и профиля храни отдельно. Удаление группы уничтожит и облачные резервные копии. Заранее сохрани нужный снимок вне группы на защищённом устройстве. Для скачивания из Blob через портал нужен доступ чтения данных с Microsoft Entra ID.

При восстановлении из локальной копии зайди на VM под `hunteradmin` по SSH с созданным ключом и `-o UserKnownHostsFile=<путь-к-ключу>.known_hosts`. Перейди в `sudo -i`. Подставь существующую дату копии и выполни на VM. Сначала проверь снимок. Старая база вместе с WAL останется отдельно. Убедись, что выполняющиеся задачи завершились. Восстановление более раннего состояния может повторить уведомления.

```sh
set -eu
cd /opt/job-hunter
snapshot=/var/backups/job-hunter/YYYY-MM-DD.db
python3 -c 'from pathlib import Path; import backup,sys; backup.verify(Path(sys.argv[1]))' "$snapshot"
systemctl stop job-hunter-{health,update,backup}.timer
exec 9>/run/job-hunter-maintenance.lock
flock -w 1200 9
export RELEASE_SHA=$(cat current)
export COMPOSE_PROJECT_NAME=job-hunter
docker compose -f compose.yaml stop
saved=$(mktemp -d /var/backups/job-hunter/rollback-XXXXXXXX)
db=/srv/job-hunter/data/job_radar.db
for file in "$db" "$db-wal" "$db-shm" "$db-journal"; do
  if test -f "$file"; then mv "$file" "$saved/"; fi
done
install -m 0600 -o 10001 -g 10001 "$snapshot" "$db"
touch hold
flock -u 9
docker compose -f compose.yaml up -d --no-build --wait --wait-timeout 155
systemctl start job-hunter-{health,backup}.timer
/opt/job-hunter/host.sh status
```

Чтобы временно прекратить расход на вычисления, на Mac проверь текущую подписку и выполни `az vm deallocate -g rg-job-hunter -n job-hunter`. Диск, IP и копии могут продолжить расходовать кредит. Для возобновления используй `az vm start -g rg-job-hunter -n job-hunter` и `--status`. Для окончательного удаления проверь содержимое группы через `az resource list -g rg-job-hunter -o table`, сохрани данные и только затем подтверди `az group delete --name rg-job-hunter`. Проверь отсутствие группы через `az group exists -n rg-job-hunter`. Отзови сеанс VM в Telegram и ненужный пароль приложения Apple.
