# Anti-Pattern: Anemic Domain Model

**Aplica-se a:** entidades de domínio de negócio, em projetos que têm uma camada ou pasta de domínio.
**Não se aplica a:** DTOs, schemas de API, modelos de persistência, configuração, eventos, mensagens e ferramentas técnicas. Uma `dataclass` só com campos é correta nesses casos.

## ANEMIC-DOMAIN · Entidade sem comportamento, regras em services
**Gravidade padrão:** MÉDIA
**Detectar:**
- Uma entidade de domínio só com atributos, enquanto services externos leem e alteram esses atributos para aplicar regras de negócio que pertencem a ela.
- A mesma regra de negócio da entidade repetida em services diferentes.
- Services com assinaturas como `OrderService.can_cancel(order)` ou `OrderService.apply_discount(order, pct)`: a decisão deveria estar em `Order`.
**Não é violação:**
- Services que orquestram várias entidades, repositórios ou integrações (Application Services).
- Entidades simples cujo negócio não tem regras além de guardar dados (CRUD).
**Exemplo:**
```python
# Antes: entidade anêmica e regra no service
@dataclass
class Order:
    status: str

class OrderService:
    def can_cancel(self, order: Order) -> bool:
        return order.status not in ("shipped", "delivered")

# Depois: a regra mora na entidade
class Order:
    def can_cancel(self) -> bool:
        return self._status not in (OrderStatus.SHIPPED, OrderStatus.DELIVERED)
```
**Correção:** mover cada regra que só usa dados da entidade para um método dela (Tell, Don't Ask) e proteger as invariantes no construtor. Princípios relacionados: SOLID-SRP, DDD-AGGREGATE.
