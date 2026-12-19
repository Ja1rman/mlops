# Лабораторная работа 3. Поиск по документам «Линии»

Портал ищет документы через MCP и SQLite FTS5, показывает дерево разделов и отвечает со ссылками на редакции и секции. Архив и черновики включаются фильтрами. [Корпус](data/corpus.json) содержит 36 карточек, 35 ID, 6 разделов и 12 подразделов. Данные восстановлены по фактам задания и дополнены синтетическими карточками. В [контрольных вопросах](data/control_questions.json) К01–К08 взяты из методички, К09–К16 — дополнительные сценарии.

Для запуска нужны kubectl и доступ к namespace `itmo-student-03`. Команды выполняются из корня репозитория.

```bash
export KUBECONFIG=/path/to/itmo-student-03.kubeconfig
openssl rand -hex 32 | tr -d '\n' | kubectl -n itmo-student-03 create secret generic line-mcp --from-file=MCP_TOKEN=/dev/stdin
kubectl apply -k lab3/deploy
kubectl -n itmo-student-03 rollout status deploy/llm-local
kubectl -n itmo-student-03 rollout status deploy/kb-mcp
kubectl -n itmo-student-03 rollout status deploy/portal
kubectl -n itmo-student-03 port-forward svc/portal 18080:8000
```

Секрет `line-mcp` создаётся один раз. Портал открывается на [localhost:18080](http://127.0.0.1:18080). Пример вопроса — «Почему комитет отложил расширение? Сверь цифры с правилами приёмки».

Локальная модель — `qwen2.5:1.5b-instruct-q4_K_M` в Ollama, работает на CPU. Веса хранятся на PVC `llm-local-models`. SHA-256 GGUF — `183715c435899236895da3869489cc30ac241476b4971a20285b1a462818a5b4`. Наличие модели и генерация проверяются отдельно.

```bash
kubectl -n itmo-student-03 exec deploy/llm-local -- ollama show qwen2.5:1.5b-instruct-q4_K_M
kubectl -n itmo-student-03 exec deploy/llm-local -- ollama run qwen2.5:1.5b-instruct-q4_K_M 'Ответь одним словом. Какого цвета снег?'
```

Облачный маршрут использует OpenAI GPT‑5.4 mini вместо llm7.io. Приватный режим, метка `local_only` и ошибки облака переводят запрос на Ollama. При нехватке источников или недоступности моделей портал показывает найденные документы (`search_only`).

Ключ OpenAI хранится в Kubernetes Secret `openai`.

```bash
read -rs openai_key
printf '%s' "$openai_key" | kubectl -n itmo-student-03 create secret generic openai \
  --from-file=OPENAI_API_KEY=/dev/stdin --dry-run=client -o yaml | kubectl apply --server-side -f -
unset openai_key
kubectl -n itmo-student-03 rollout restart deploy/portal
```

Контейнер `openai-ssh` в Pod портала открывает SOCKS-туннель к VPS. Параметры подключения хранятся в Secret `line-openai-ssh`. Через туннель идут только запросы к `api.openai.com:443`. Портал обращается к MCP и Ollama напрямую внутри кластера.

## Сравнение маршрутов

Скрипт дважды задаёт каждый вопрос К01–К08 с одинаковыми фильтрами. В обычном режиме портал запрашивает краткий ответ у OpenAI, в приватном Ollama выбирает выдержки из документов. Задержка измеряется от отправки запроса до получения ответа портала.

```bash
python3 lab3/compare.py
```

20 декабря 2026 года OpenAI через туннель вернул список моделей (`200`), включая GPT‑5.4 mini. При генерации API вернул `429 credit_balance_exhausted`. На К01 с фильтром «Группы и каналы» портал один раз вызвал MCP, затем OpenAI и Ollama. В ответе указан лимит 5 000 активных подписчиков со ссылкой на M‑05 версии 2.0.

После ошибки квоты портал приостановил обращения к OpenAI на 30 минут. Все 16 ответов в парном прогоне дала Ollama. Сравнить качество двух моделей при таком результате нельзя.

| Режим | Причина выбора Ollama | Нужные источники | Медиана времени ответа |
|---|---|---:|---:|
| Обычный, первый запрос | Пауза после ошибки квоты | 8 из 8 | 18,73 с |
| Приватный, повтор того же вопроса | Только локальная модель | 8 из 8 | 3,13 с |

В каждой паре поиск вернул одинаковые карточки. В семи парах совпал и текст ответа. На К07 при повторе добавилась лишняя выдержка о видеозвонках. На К08 портал указал, что дата запуска не определена. [Ответы и замеры](evidence/questions.json)

До серии запросов Ollama использовала 2m CPU и 1106 МиБ памяти, во время генерации — 999m CPU и 1139 МиБ. [Состояние кластера](evidence/cluster.json)

## Проверка переключения

Для проверки переключения в кластере отдельно запускается имитатор. Пробросы портов запускаются в разных терминалах.

```bash
kubectl apply -f lab3/deploy/demo.yaml
kubectl -n itmo-student-03 port-forward svc/portal-demo 18082:8000
kubectl -n itmo-student-03 port-forward svc/cloud-mock 18083:8000
```

Портал демонстрации открывается на [localhost:18082](http://127.0.0.1:18082). Один и тот же вопрос задаётся до `429`, после включения сбоя и после возврата в `ok` и окончания паузы.

```bash
curl -fsS http://127.0.0.1:18083/control -H 'Content-Type: application/json' -d '{"mode":"rate_limit","retry_after":2}'
curl -fsS http://127.0.0.1:18083/control -H 'Content-Type: application/json' -d '{"mode":"ok"}'
```

Проверены переключение на Ollama при `429` и возврат к имитатору после восстановления. Завершение проверки — `kubectl delete -f lab3/deploy/demo.yaml`. [Трасса переключения](evidence/routing.json)

[CI](../.github/workflows/line-ci.yml) проверяет поиск, MCP и маршрутизацию. Из `main` развёртываются портал, MCP и Ollama. Результаты сохранены в [evidence/](evidence/).

## Скриншоты

Готовность Pod и ответ локальной Ollama.

![Pod в Kubernetes и ответ Ollama](evidence/screenshots/pods-ollama.png)
