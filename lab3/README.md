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

При наличии секрета `line-openai-ssh` дополнительный контейнер в Pod портала открывает локальный SOCKS-туннель. Из этого секрета портал получает `CLOUD_PROXY_URL` и применяет его только к `https://api.openai.com`. SSH проверяет ключи хостов, а HTTP-клиент проверяет сертификат OpenAI. При обрыве туннель переподключается, а портал может отвечать через Ollama.

## Сравнение маршрутов

Скрипт отправляет К01–К08 в обычном и приватном режимах с одинаковыми фильтрами. В отчёте сохраняются фактический маршрут, задержка, ответ и источники. OpenAI формирует краткий ответ, Ollama выбирает выдержки из документов.

```bash
python3 lab3/compare.py
```

В учебном кластере запрос К01 к OpenAI получил `403 unsupported_country_region_territory`. Портал переключил его на Ollama и вернул ссылку на M‑05 версии 2.0. Сравнение качества ответов возможно после восстановления доступа к OpenAI API.

Ollama вернула нужные источники для всех восьми вопросов. Задержка составила 3,4–24,7 с. В ответах К01 и К07 есть дополнительные выдержки. [Ответы и замеры](evidence/questions.json)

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
