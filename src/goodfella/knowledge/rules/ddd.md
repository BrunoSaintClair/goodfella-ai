# Domain-Driven Design (DDD) — padrões táticos

**Aplica-se a:** código de domínio de negócio (entidades, regras e serviços que modelam o negócio), em projetos que têm uma camada ou pasta de domínio.
**Não se aplica a:** ferramentas técnicas (CLIs, bibliotecas, scripts, infraestrutura), DTOs, configuração e testes. Não exija Aggregates, Value Objects ou Domain Events de código que não modela um negócio.

## DDD-LANG · Linguagem Ubíqua
**Gravidade padrão:** BAIXA
**Detectar:**
- Classes de domínio com nomes genéricos que escondem o conceito de negócio (`DataProcessor`, `HelperManager`, `ServiceUtils`).
**Não é violação:**
- Nomes técnicos em código técnico (`HttpClient`, `Cache`, `Parser`).
**Correção:** usar o termo do negócio (`OrderFulfillment`, `InventoryReservation`).

## DDD-VALUE · Value Objects para conceitos com regras
**Gravidade padrão:** BAIXA
**Detectar:**
- Um conceito de domínio com validação ou regras próprias (CPF, e-mail, dinheiro com moeda) representado por `str`/`float` e validado repetidamente em vários lugares.
**Não é violação:**
- Usar tipos primitivos para dados sem regra própria (nomes, contadores, flags, IDs opacos).
- Passar primitivos entre camadas técnicas ou para bibliotecas.
**Correção:** criar um Value Object imutável que valida na construção (ex: `Money(100, "BRL")`).

## DDD-AGGREGATE · Aggregates e Repositórios
**Gravidade padrão:** MÉDIA
**Detectar:**
- Código que altera entidades filhas diretamente, sem passar pela raiz do Aggregate que garante as invariantes.
- Repositório de domínio que expõe SQL ou devolve linhas/DTOs do banco em vez de objetos do domínio.
**Não é violação:**
- Consultas de leitura (relatórios, listagens) que devolvem DTOs fora do modelo de domínio.
**Correção:** expor operações pela raiz (`order.add_item(...)`) e repositórios com `find_by_id()`, `save()`, `remove()`.

## DDD-SERVICE · Domain Services e Domain Events
**Gravidade padrão:** BAIXA
**Detectar:**
- Domain Service com estado mutável ou que acessa infraestrutura diretamente.
- Domain Event que contém lógica de negócio ou altera estado (eventos são fatos imutáveis no passado: `OrderPlaced`).
**Não é violação:**
- Application Services que acessam repositórios e integrações: orquestrar infraestrutura é o papel deles.
**Correção:** serviço de domínio sem estado, recebendo tudo por parâmetro; eventos como dados imutáveis.
