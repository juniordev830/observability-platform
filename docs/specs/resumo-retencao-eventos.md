# Faixa de retenção no resumo local

Para saber quais sequências ainda podem aparecer em `/events`, o resumo
`/summary` expõe capacidade, total retido e as sequências mais antiga e
mais recente ainda presentes. O resumo não inclui textos nem atributos.

- O campo existente `events_retained` mantém o valor e o tipo.
- As duas contagens e as duas pontas usam a mesma amostra do armazenamento.
- Sem eventos (incluindo após limpar), as pontas são nulas. Novos eventos
  não reutilizam sequências removidas.
- A resposta e os filtros da rota `/events` permanecem iguais.
