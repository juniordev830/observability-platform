# Filtro de categoria no log de eventos

Uma categoria de filtro usa a mesma sintaxe de uma categoria registrada:
começa por letra minúscula e pode incluir até 64 caracteres entre letras
minúsculas, números, ponto, sublinhado e hífen. O filtro omitido não restringe
a lista. Uma categoria bem formada sem registros retorna uma lista vazia.

Em `GET /events`, uma categoria informada mas vazia ou inválida recebe 400.
O cursor, o limite e os resultados válidos não mudam.
