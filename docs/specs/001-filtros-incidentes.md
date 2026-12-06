# Filtros de incidentes

A API local deve permitir focar nos incidentes que ainda precisam de atenção.
`GET /incidents` mantém a lista atual. Os parâmetros opcionais `state` e
`severity` são combinados por interseção, preservando a ordem. Filtros
vazios, desconhecidos ou repetidos retornam 400; ausência de correspondência
retorna uma lista vazia. `HEAD` informa o tamanho da mesma resposta, sem corpo.
O servidor continua local e em memória.
