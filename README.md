# Observability Platform

**Navegação** · [Executar](#executar) · [Endpoints](#endpoints) · [Biblioteca de métricas](#biblioteca-de-métricas) · [Código e estudo](docs/ENGENHARIA_REVERSA.md)

Serviço de observabilidade **local** em Python 3.12, sem dependências externas.
A biblioteca mantém compatibilidade com os endpoints originais e adiciona
métricas Prometheus, janelas deslizantes, SLOs, alertas, incidentes e diagnósticos JSON.

> **Escopo:** demonstração de engenharia de software e testes. Não é um produto
> de monitoramento distribuído nem um substituto para Prometheus/Grafana.


<!-- mapa-arquitetura: referencia-2026-12-17 -->
## Mapa da arquitetura

API e registradores locais, sem coletor externo.

```mermaid
flowchart TD
  subgraph MAPA["Fluxo do projeto"]
    A("HTTP loopback · Host local<br/>até 32 conexões ativas · server.py")
    B("Métricas e eventos · Unicode e timestamps válidos<br/>telemetry.py")
    C("Saúde, SLO e incidentes · timestamps validados<br/>monitoring.py")
    D("Respostas HTTP · metadados e contagens<br/>server.py")
    %% import-map:start
    C -->|"importa"| B
    A -->|"importa"| C
    A -->|"importa"| B
    %% import-map:end
    B -->|"fornece métricas e eventos"| D
    C -->|"fornece diagnósticos"| D
  end
  classDef componente fill:#f1f3ff,stroke:#8b80ad,color:#222440;
  classDef resultado fill:#e6f4ea,stroke:#82a993,color:#20362b;
  class A,B,C componente;
  class D resultado;
  style MAPA fill:#e4e8fb,stroke:#9b8cba,color:#232642;
```

Código e referência: [`server.py`](server.py) · [`telemetry.py`](telemetry.py) · [`monitoring.py`](monitoring.py).

As setas de importação são geradas a partir dos módulos Python da raiz. Use
`python tools/update_architecture.py --check` para conferir, ou omita `--check`
para atualizar somente as setas e os nós gerados. O GitHub Actions verifica mudanças
na branch principal e oferece um patch; quando a política do repositório permitir,
abre um PR de revisão sem gravar na branch principal.

## Executar

Requer Python 3.10 ou superior (CI: 3.12).

~~~bash
python server.py
~~~

O servidor escuta **somente em 127.0.0.1:9091** por padrão.
`new_server` aceita apenas os hosts `127.0.0.1` e `localhost`, ambos
vinculados ao IPv4 numérico de loopback. Para testes automatizados, a
porta 0 escolhe uma porta local livre. Não use endereços de todas as interfaces.

GET e HEAD exigem um único cabeçalho `Host` local, com a porta efetiva
do servidor (por exemplo, `127.0.0.1:9091` ou `localhost:9091`).
Na porta padrão HTTP 80, o número é opcional. O alvo deve ser um caminho
local em formato de origem (`/events?limit=10`), não uma URL absoluta,
autoridade alternativa ou fragmento. A rejeição retorna HTTP 400 com
mensagem genérica e sem consultar diagnósticos; HEAD não inclui corpo.
Clientes que configuravam host não local, enviavam HTTP sem Host ou
utilizavam proxies anteriormente precisam adaptar o uso.

### Primeiro diagnóstico: processo ativo, dependência indisponível

Copie o bloco abaixo na raiz do projeto. Ele inicia uma instância isolada em
loopback, com porta livre e uma dependência fictícia obrigatória em falha.
Não é preciso executar `server.py` em outro terminal.

~~~bash
python - <<'PYTHON'
import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

from monitoring import HealthRegistry
from server import new_server

checks = HealthRegistry()
checks.register("dependencia_demo", lambda: False)
with new_server(port=0, health_checks=checks) as server:
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        for path in ("/health", "/ready", "/health/details"):
            url = f"http://127.0.0.1:{server.server_port}{path}"
            try:
                response = urlopen(url, timeout=3)
            except HTTPError as error:
                response = error
            with response:
                result = json.load(response)
                print(path, response.code)
                if path == "/health/details":
                    print("failed_required:", result["summary"]["failed_required"])
                    print("failed_optional:", result["summary"]["failed_optional"])
    finally:
        server.shutdown()
        worker.join()
PYTHON
~~~

Resultado esperado:

~~~text
/health 200
/ready 503
/health/details 503
failed_required: 1
failed_optional: 0
~~~

O processo responde, mas não está pronto: uma verificação obrigatória falhou.
Se esse único check for registrado com `required=False`, os três códigos serão
200; o relatório ainda indicará `failed_optional: 1` no JSON de detalhes.

## Endpoints

| Rota | Resposta | Observações |
| --- | --- | --- |
| GET/HEAD /health | 200, status ok | Liveness independente das dependências |
| GET/HEAD /ready | 200 ou 503 | Readiness com checks obrigatórios |
| GET/HEAD /metrics | 200, Prometheus text | Contadores originais + métricas HTTP |
| GET/HEAD /health/details | 200 ou 503, JSON | Detalhes de checks e duração |
| GET/HEAD /summary | 200, JSON | SLO, alertas, incidentes e métricas |
| GET/HEAD /alerts | 200, JSON | Estado atual das regras de alerta |
| GET/HEAD /incidents | 200 ou 400, JSON | Incidentes locais; filtros opcionais `state` e `severity` |
| GET/HEAD /events | 200, JSON | Eventos auditáveis com paginação |
| GET/HEAD /events/count | 200 ou 400, JSON | Contagem dos eventos retidos sem detalhes |

Use `/events/count?category=job&after=3` para obter somente `{"count": N}`
com categoria e cursor opcionais, sem mensagens, atributos, timestamps ou identificadores.
A contagem não é paginada e considera apenas eventos ainda retidos; não recupera perdas
de retenção. É uma leitura sob trava, não anonimização: grupos pequenos podem permitir
inferências. Consultas ambíguas ou parâmetros desconhecidos retornam 400.

A rota /events aceita category, after (cursor de sequência), limit (1 a 500),
metadata_only (true ou false, padrão false) e through (teto inclusivo opcional).
Ambas as rotas /events e /events/count aceitam through: use
`/events/count?after=3&through=12` ou `/events?after=3&through=12&limit=20`
para consultar somente sequências maiores que 3 e menores ou iguais a 12.
O teto deve ser inteiro decimal não negativo e não pode ser menor que after;
limites iguais retornam vazio/zero. Sem through, o comportamento anterior é preservado.
Em ambas as rotas, cursores e limite (quando disponível) aceitam apenas dígitos ASCII,
sem sinais, espaços, sublinhados ou dígitos de outros alfabetos. Zeros à esquerda
são aceitos; os limites numéricos continuam sendo validados. A biblioteca também
valida a categoria em list() e count_matching(), rejeitando categorias malformadas.
Fixar o latest_sequence obtido de /summary antes da paginação impede incluir
eventos acrescentados depois desse teto, mas não cria um snapshot: a retenção
ou a limpeza do buffer ainda pode remover eventos durante a consulta.
Use `/events?metadata_only=true&limit=20` para consultar apenas sequência,
timestamp e categoria, sem mensagem nem atributos, após filtros e paginação.
Categoria e horário ainda podem revelar contexto; a opção não autentica a
consulta nem anonimiza o conteúdo original em memória.
A categoria segue a mesma sintaxe do registro de eventos: até 64 caracteres,
começando com letra minúscula. Uma categoria inválida retorna 400; uma válida
sem correspondências retorna a lista vazia.
Os eventos são retornados em ordem crescente de sequência, começando pelos mais
antigos ainda retidos. Para a próxima página, use a última sequência recebida como
`after`. A retenção pode remover eventos anteriores ao cursor; não há garantia de
entrega após a remoção. Em `/summary`, `event_retention` mostra a capacidade,
a contagem retida e as sequências mais antiga (`oldest_sequence`) e mais recente
(`latest_sequence`) ainda disponíveis. Se não houver eventos retidos, ambas são
`null`. `events_retained` continua trazendo a mesma contagem. A faixa é um
diagnóstico da coleta atual, não uma garantia para consultas futuras.
Parâmetros inválidos retornam 400. Rotas desconhecidas retornam 404.
Ao registrar eventos ou criar, reconhecer e resolver incidentes, o relógio
injetado deve retornar um número finito (não booleano). Se falhar ou retornar
valor inválido, a operação não consome sequências/IDs, altera estados nem
anexa notas. Isso evita timestamps não representáveis em JSON estrito.
As respostas têm Cache-Control: no-store e X-Content-Type-Options: nosniff.
O método HEAD devolve os mesmos cabeçalhos, sem corpo.

Os dois contadores de respostas HTTP em `/metrics` incluem a própria coleta
(`demo_responses_total` por código e `http_responses_total` por método e código).
A duração dessa coleta é registrada após gerar o relatório e só aparece em coletas posteriores.

## Biblioteca de métricas

~~~python
from telemetry import MetricRegistry

registry = MetricRegistry(max_series=100)
registry.register_counter("orders_total", "Pedidos processados", ("result",))
registry.register_gauge("workers_active", "Trabalhadores ativos")
registry.register_histogram("processing_seconds", "Tempo de processamento",
                            buckets=(0.1, 0.5, 1, 5))
registry.increment("orders_total", labels={"result": "success"})
registry.set_gauge("workers_active", 2)
registry.observe("processing_seconds", 0.35)
print(registry.render())
print(registry.snapshot())
~~~

O registro exige nomes Prometheus válidos, conjuntos de labels exatos e valores
finitos. Textos com substitutos UTF-16 isolados são rejeitados antes de alterar
métricas, eventos, alertas, incidentes ou nomes de verificações de saúde, preservando
acentos e emojis válidos. Se o detalhe publicado por um callback de saúde contiver
Unicode inválido, a verificação falha com uma mensagem genérica. Isso evita que
um registro inválido impeça a exportação UTF-8 dos diagnósticos. Séries têm limite
configurável para impedir crescimento ilimitado.
Histogramas geram buckets cumulativos, soma e contagem. A exportação conserva
a precisão de ida e volta dos números e não arredonda fronteiras distintas
para um mesmo rótulo `le`. Operações são protegidas
por RLock; snapshots são cópias independentes. A leitura ordena e agrupa
as séries uma só vez por relatório, inclusive em registros com muitas
famílias, preservando a ordenação e as famílias sem amostras.
Acúmulos que excedam a faixa de números finitos são rejeitados com `MetricError`
antes de alterar o valor anterior. Em histogramas, a rejeição também preserva
a contagem e os buckets; inteiros grandes demais recebem o mesmo erro de domínio.

## Janelas temporais e eventos

~~~python
from telemetry import EventLog, RollingWindow

latency = RollingWindow(seconds=60, capacity=1000)
latency.add(0.05)
latency.add(0.2)
print(latency.summary())  # média, p50, p95, taxa, total

events = EventLog(capacity=500)
events.append("deploy", "Serviço iniciado", {"environment": "local"})
print(events.list(category="deploy", after=0, limit=20))
~~~

Cada resumo calcula contagem, total, média, taxa e percentis da mesma amostra da janela.
Interpolações entre valores finitos de sinais opostos evitam overflow da
diferença. Se a soma ou taxa não puder ser calculada como número finito,
a consulta lança `MetricError` (não devolve `Infinity`/`NaN`), sem descartar
as amostras por causa desse erro.
A janela descarta amostras antigas; o log preserva somente os eventos mais
recentes, com IDs sequenciais para paginação. Tudo fica **em memória**.

## Health checks e SLO

~~~python
from monitoring import HealthRegistry, SLOTracker

health = HealthRegistry()
health.register("database", lambda: (True, "conexão local ok"))
health.register("cache", lambda: False, required=False)
print(health.evaluate().to_dict())

slo = SLOTracker(target=0.99, window_seconds=3600)
slo.record(True)
slo.record(False)
print(slo.snapshot().to_dict())
~~~

Um check opcional com falha não derruba o readiness. O relatório não expõe
mensagens de exceção internas, apenas o tipo da exceção. O SLO usa amostras
de sucesso/falha e calcula razão observada, orçamento de erros e burn rate.
Sem tráfego, conformidade é desconhecida (null no JSON).

## Alertas e incidentes

Na API local, `/incidents?state=open&severity=critical` lista apenas incidentes
abertos e críticos. Estados: `open`, `acknowledged`, `resolved`. Gravidades:
`info`, `warning`, `critical`. Sem filtros, a API retorna a lista completa.

~~~python
from monitoring import AlertManager, AlertRule, IncidentStore

alerts = AlertManager()
alerts.register(AlertRule("latency_high", threshold=0.5,
                          operator=">", for_seconds=10, severity="warning"))
alerts.evaluate("latency_high", 0.8)  # pending até 10 s de violação contínua
print(alerts.status())

incidents = IncidentStore()
incident = incidents.create("API lenta", "warning")
incidents.acknowledge(incident["id"])
incidents.add_note(incident["id"], "Análise em andamento")
incidents.resolve(incident["id"], "Serviço normalizado")
print(incidents.summary())
~~~

As regras suportam operadores de comparação, estados inactive, pending e firing,
silenciamentos temporários e histórico de transições. Incidentes suportam criação,
reconhecimento, notas e resolução, com validação de transições.
Ao avaliar um lote com `alerts.evaluate_all({"latency_high": 0.8})`,
uma regra desconhecida ou observação inválida rejeita o lote inteiro sem
alterar o estado ou o histórico dos alertas.

## Integração com o servidor

~~~python
from monitoring import HealthRegistry, AlertRule
from server import new_server

checks = HealthRegistry()
checks.register("dependency", lambda: True)
server = new_server(port=0, health_checks=checks)
server.observability["events"].append("deploy", "Inicializado")
server.observability["alerts"].register(AlertRule("high_errors", 5))
# Em aplicações reais, gerencie serve_forever(), shutdown() e server_close().
server.server_close()
~~~

O servidor expõe somente **leituras** HTTP. Mutação de alertas, eventos e
incidentes ocorre pela API Python local. Não há autenticação nem persistência.

## Testes

~~~bash
python -m compileall -q .
python -m unittest discover -s tests -v
~~~

Os testes incluem compatibilidade de /health, /ready, /metrics, HEAD,
erros HTTP, contadores concorrentes, labels escapadas, cardinalidade, histogramas,
percentis, retenção de eventos, falhas de dependências, SLOs, silenciamento,
máquina de estados de alertas e ciclo de vida de incidentes.

## Pacote de demonstração local (0.1.0)

Para validar uma cópia independente do Git, execute na raiz:

~~~bash
python tools/package_source.py
python -m zipfile -e dist/observability-platform-0.1.0-source.zip /tmp/obs-demo
cd /tmp/obs-demo
python -m unittest discover -s tests -v
python tools/update_architecture.py --check
python server.py
~~~

O pacote contém apenas fontes, documentação e testes explicitamente listados,
sem caches, dados coletados, executáveis ou dependências externas. Dois builds
dos mesmos arquivos têm o mesmo conteúdo binário; o destino deve ser novo.
Cada fonte regular tem limite de 2.000.000 bytes. O gerador confere os
metadados das fontes antes da montagem e da publicação, verifica o ZIP
temporário (lista e CRC), sincroniza-o e publica por hardlink exclusivo.
Falhas de montagem não deixam um pacote parcial no destino. O checkout deve
ser estável e confiável e o destino deve permitir hardlinks; a conferência
não equivale a um snapshot atômico.
Para voltar à versão anterior, use uma cópia limpa do commit correspondente
e reinicie a instância local; o estado em memória não migra.

Não há licença de software declarada no repositório. O pacote serve à validação
privada pelo mantenedor; não concede direitos de redistribuição nem constitui
uma versão comercial publicada. O README descreve o escopo demonstrativo.

## Segurança, limites e evolução

- **Não exponha a porta na internet**. O bind aceita somente loopback;
  a validação de Host/porta reduz a exposição dos diagnósticos em requisições
  de autoridade não local. Não é autenticação: processos locais ainda podem
  acessar o serviço, e proxies/túneis podem contornar a fronteira de rede.
  Faltam autenticação, TLS, limitação de taxa e isolamento operacional.
  O servidor local limita a 32 conexões em processamento simultâneo;
  conexões excedentes são encerradas antes de interpretar HTTP. Cada socket
  possui timeout de inatividade de 5 segundos. O limite não é uma quota
  por cliente, não implica resposta HTTP 503 e não garante tempo máximo
  de requisição (callbacks lentos e fluxos de dados contínuos podem ocupar slots).
- Não armazene segredos ou dados pessoais em labels, mensagens ou incidentes.
- Os armazenamentos são locais, limitados e voláteis; reiniciar perde o estado.
- Health checks são síncronos; callbacks lentos podem atrasar a resposta.
- Não há agregação entre processos, persistência, tracing distribuído nem
  garantias de entrega de alertas. Futuras integrações podem incluir
  OpenTelemetry, Prometheus, Grafana e um armazenamento durável.

Projeto mantido em https://github.com/juniordev830.

## Resumo das verificações de saúde

`GET /health/details` inclui agora a chave `summary` com `total`, `required`, `optional`, `failed_required` e `failed_optional`. Isso permite distinguir dependências opcionais degradadas de falhas que derrubam a prontidão do serviço. A decisão de `status` e os endpoints anteriores permanecem iguais. Os testes abrangem resposta HTTP, falhas mistas e registro vazio.

## Verificação antes de contribuir

O [guia de validação](docs/GUIA_DE_VALIDACAO.md) descreve o estado do código, as verificações reproduzíveis e os riscos a observar ao revisar novas alterações.

## Resumo de respostas HTTP

Com o servidor local em execução, salve uma coleta e leia a distribuição por
classe de status. O relatório AWK mostra a quantidade e o percentual sobre as
respostas acumuladas desde o início do processo, incluindo a coleta em
`/metrics`. Uma coleta com todos os contadores zerados exibe 0,00% em cada classe.

```sh
curl -fsS http://127.0.0.1:9091/metrics -o coleta.prom
LC_ALL=C awk -f tools/resumo-http.awk coleta.prom
```

Os nomes de verificações de saúde rejeitam caracteres de controle e entradas somente com espaços, evitando linhas falsificadas em relatórios. O gerenciador de alertas limita a retenção a 10.000 transições e cada consulta a 1.000 eventos; offsets e limites booleanos ou fracionários são rejeitados.

## Código e roteiro de estudo

Qual sinal distingue uma aplicação acessível de uma aplicação pronta para receber carga? O [guia de engenharia reversa](docs/ENGENHARIA_REVERSA.md) reúne o mapa dos módulos e uma pergunta técnica baseada no projeto.

Mantido por [João Junior](https://github.com/juniordev830).
