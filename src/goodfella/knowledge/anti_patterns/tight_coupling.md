# Anti-Pattern: Tight Coupling (Acoplamento Forte)

**Aplica-se a:** regras de negócio e módulos reutilizáveis que precisam ser testados ou trocados de forma isolada.
**Não se aplica a:** o ponto de montagem da aplicação (main, factories), scripts e glue code, onde ligar peças concretas é o objetivo.

## COUPLING-CONCRETE · Dependência criada dentro da classe
**Gravidade padrão:** MÉDIA
**Detectar:**
- A classe instancia por conta própria banco, rede, fila ou e-mail (`self.repo = PostgresOrderRepository()`), e por isso não pode ser testada sem essa infraestrutura.
**Não é violação:**
- Instanciar objetos de valor, coleções ou classes puras da biblioteca padrão.
**Exemplo:**
```python
# Antes: acoplado a Postgres e SMTP
class PlaceOrder:
    def __init__(self):
        self.repo = PostgresOrderRepository()
        self.notifier = SmtpEmailSender()

# Depois: dependências injetadas por interface
class PlaceOrder:
    def __init__(self, repo: OrderRepository, notifier: NotificationPort):
        self._repo = repo
        self._notifier = notifier
```
**Correção:** receber a dependência pelo construtor, tipada por uma interface ou Protocol, e montar as classes concretas no ponto de montagem. Princípio relacionado: SOLID-DIP.

## COUPLING-GLOBAL · Estado global mutável e dependências circulares
**Gravidade padrão:** MÉDIA
**Detectar:**
- Módulos que leem e alteram a mesma variável global mutável para se comunicar.
- Dois módulos que se importam mutuamente (A importa B e B importa A).
- Um módulo que acessa atributos privados (`_atributo`) de outro módulo.
**Não é violação:**
- Constantes globais imutáveis e singletons sem estado (ex: um logger).
**Correção:** passar o estado explicitamente por parâmetro, extrair o que é compartilhado para um terceiro módulo, ou expor uma operação pública em vez do atributo privado.
