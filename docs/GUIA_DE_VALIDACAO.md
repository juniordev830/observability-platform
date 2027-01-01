# Operação e qualidade — Observability Platform

## Escopo existente

Servidor Python local com endpoints de saúde, prontidão e métricas Prometheus da própria aplicação, diagnósticos JSON, alertas, eventos e incidentes em memória. Não há coletor remoto ou armazenamento durável.

## Código e testes

`server.py`, `telemetry.py`, `monitoring.py`, `tests/test_server.py`, `tests/test_readiness.py`, `tests/test_metric_precision.py`.

## Reprodução local

`python -m unittest discover -s tests -v`; `python server.py`; acessar `/health`, `/ready` e `/metrics`.

Ao alterar funcionalidade, registrar no PR os comandos executados e os resultados; não tratar verificações não executadas como aprovadas.

## Cenários a incluir na regressão

Testar GET/HEAD em prontidão, contagem de requisições, cliente que desconecta e concorrência em leitura de métricas.

## Benchmark de leitura local (25/12/2026)

Python 3.12.16, Linux x86_64, servidor em loopback com 500 eventos e 1.000
incidentes fictícios, 1 aquecimento e 20 requisições sequenciais por rota.
Tempo medido no cliente com leitura integral da resposta HTTP.

| Rota | p50 (ms) | p95 (ms) |
| --- | ---: | ---: |
| /health | 0,638 | 0,797 |
| /metrics | 0,688 | 0,813 |
| /summary | 0,842 | 0,957 |
| /events?limit=100 | 0,828 | 0,995 |
| /incidents | 2,875 | 3,149 |

Uma consulta completa de incidentes transferiu 165.480 bytes. Esse cenário não
é teste de carga concorrente nem de rede remota; não define SLA e o resultado
depende do ambiente. Os testes verificam o limite de séries, retenção, estados
e concorrência atômica dos contadores. As amostras de negócio são fictícias.

## Riscos e evolução

Não expor métricas internas sem autenticação e segmentação de rede em uso real; identificar claramente que o serviço é demonstrativo.

### Checklist de entrega

- [ ] Novo comportamento ligado a caso de uso real.
- [ ] Testes e exemplo documentados, quando aplicável.
- [ ] Nenhum segredo ou dado de cliente adicionado.
- [ ] Código revisado em branch, sem merge automático.

### Fronteira HTTP local

A suíte `test_diagnostics_http.py` verifica que o construtor rejeita hosts
não locais sem abrir sockets, que `localhost` vincula 127.0.0.1, e que
GET/HEAD com Host ausente, duplicado, não local ou porta divergente, URL
absoluta, autoridade alternativa ou fragmento recebem HTTP 400 sem expor
eventos sintéticos. O mesmo endpoint continua retornando os dados fictícios
quando a autoridade é local e válida. Execute apenas em loopback. Essa
proteção não autentica processos locais nem substitui controles operacionais.

### Limite de conexões locais

Os testes exercitam a saturação com um slot e callback fictício bloqueado,
confirmam que uma conexão excedente é encerrada, liberam o callback e
verificam a recuperação de GET /health. Outra regressão envia cabeçalho
incompleto a um socket local com timeout reduzido e confirma fechamento
e recuperação. Os defaults são 32 conexões em processamento e 5 segundos
de inatividade no socket; não são limites de duração de callbacks nem SLA.


## Benchmark de registro com muitas famílias (26/12/2026)

Python 3.12.16, Linux x86_64, medições locais sem HTTP, uma série gauge
fictícia por família, um aquecimento e mediana de sete chamadas de cada
método (milissegundos). Mesmo cenário antes/depois do agrupamento:

| Famílias | snapshot antes | snapshot depois | render antes | render depois |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 0,014 | 0,007 | 0,017 | 0,010 |
| 100 | 0,816 | 0,058 | 0,825 | 0,084 |
| 1.000 | 74,237 | 0,800 | 75,342 | 0,957 |

O registro ordenava e examinava todas as séries uma vez por família;
agora agrupa uma única vez por leitura. A regressão automatizada confere
uma única passagem, ordenação dos resultados e famílias sem amostras;
não depende de limites temporais. A medição não é SLA nem simulação de
carga concorrente. Para reproduzir cada tamanho:

```python
from statistics import median
from time import perf_counter
from telemetry import MetricRegistry

for size in (10, 100, 1000):
    registry = MetricRegistry()
    for i in range(size):
        name = f"metric_{i:04d}"
        registry.register_gauge(name, "Synthetic")
        registry.set_gauge(name, i)
    for method in (registry.snapshot, registry.render):
        method()
        times = []
        for _ in range(7):
            start = perf_counter()
            method()
            times.append((perf_counter() - start) * 1000)
        print(size, method.__name__, median(times))
```

## Integridade de timestamps

A regressão HTTP usa relógios sintéticos inválidos (NaN, infinidades,
booleano, texto, overflow e exceção) para verificar ausência de mutação
em eventos e incidentes. Após restaurar um relógio válido, comprova IDs
e sequências contínuos e JSON estrito em /events, /events?metadata_only=true
e /incidents. Não valida sincronização do relógio físico.

### Contagem de eventos retidos

A rota GET/HEAD /events/count aceita category, after e through. O teste HTTP
preenche 502 eventos fictícios no buffer de capacidade 500 e verifica a
contagem após um cursor, a ausência de payload na representação e a limpeza
do buffer. A consulta não é um total histórico; entradas descartadas pelo
buffer não são recuperáveis. O resultado não inclui identificação de eventos.
As regressões também comparam contagem e paginação com teto inclusivo fixo,
excluem eventos novos acima dele, verificam limites inválidos e retenção.
A consulta não congela a retenção e não oferece anonimização.

### Integridade do pacote de fontes

Os testes de pacote simulam escrita interrompida, alteração detectável de
uma fonte durante a montagem e arquivos no limite de 2.000.000 bytes ou
acima. Validam ausência de ZIP parcial, preservação de destino existente,
lista, CRC e reconstrução idêntica. O diretório deve ser confiável e o
filesystem permitir hardlinks; não é um snapshot atômico.

### Consistência da consulta de eventos

Verifique que /events e /events/count rejeitam os mesmos cursores malformados,
como after=%2B0, after=0_0 ou after=%EF%BC%90 (HTTP 400). A paginação também
rejeita essas formas em limit. after=00 é válido. Na biblioteca, list e
count_matching rejeitam uma categoria malformada; categorias válidas sem
correspondência retornam página vazia ou zero. Consulte os testes
StrictEventParameterTests.
