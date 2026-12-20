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

Основная модель — `GigaChat/GigaChat-4-708B-A41` через [Cloud.ru Foundation Models](https://cloud.ru/docs/foundation-models/ug/topics/concepts__gigachat). В приватном режиме и при наличии документов с меткой `local_only` портал сразу обращается к Ollama. При сбое GigaChat тот же вопрос и отобранные фрагменты передаются локальной модели. Если ответ подтвердить не удалось, портал показывает найденные документы (`search_only`).

Токен сервисного аккаунта Cloud.ru хранится в Kubernetes Secret `line-gigachat`.

```bash
read -rs cloud_key
printf '%s' "$cloud_key" | kubectl -n itmo-student-03 create secret generic line-gigachat \
  --from-file=CLOUD_API_KEY=/dev/stdin --dry-run=client -o yaml | kubectl apply --server-side -f -
unset cloud_key
kubectl -n itmo-student-03 rollout restart deploy/portal
```

## Сравнение GigaChat и Ollama

Скрипт задаёт каждый вопрос К01–К08 в обычном и приватном режимах с одинаковыми фильтрами. GigaChat формулирует ответ, а локальная Qwen выбирает фрагменты, которые портал показывает дословно. Время измеряется от отправки запроса до получения ответа портала.

```bash
python3 lab3/compare.py
```

В итоговом прогоне поиск вернул одинаковые карточки в каждой паре. Все восемь обычных запросов обработал GigaChat. Для приватных запросов в журнале зафиксировано ноль вызовов облака.

| Модель | Ответы с нужными источниками | Медиана времени ответа |
|---|---:|---:|
| GigaChat 4 | 8 из 8 | 3,64 с |
| Qwen 2.5 в Ollama | 8 из 8 | 2,51 с |

Ollama уже была прогрета предыдущим прогоном. На К07 GigaChat ответил только про Firefox и iOS, а Qwen добавила три лишние выдержки. На К08 обе модели указали, что дата запуска видеозвонков не установлена. [Ответы и замеры](evidence/questions.json)

При первом прогоне нагрузка на Pod Ollama выросла с 2m до 814m CPU, память — с 21 до 1135 МиБ. [Состояние кластера](evidence/cluster.json)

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
