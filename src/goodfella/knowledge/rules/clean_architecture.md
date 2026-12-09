# Clean Architecture

**Aplica-se a:** projetos que adotam camadas explícitas (pastas ou módulos como `domain/`, `entities/`, `use_cases/`, `application/`, `adapters/`, `infrastructure/`).
**Não se aplica a:** scripts, CLIs pequenas, bibliotecas utilitárias e protótipos. Não critique um projeto por não usar Clean Architecture: avalie apenas a coerência das camadas que ele já declara.

## CLEAN-DEP · Regra de Dependência
**Gravidade padrão:** ALTA
**Princípio:** dependências de código apontam só para dentro. Camadas, de dentro para fora: Entities → Use Cases → Interface Adapters → Frameworks & Drivers. Uma camada pode depender de **qualquer** camada mais interna, nunca de uma mais externa.
**Detectar:**
- Um módulo de `domain/` ou `entities/` importando algo de `adapters/`, `infrastructure/`, de um framework web ou de um ORM.
- Um use case importando um controller, uma view ou um objeto HTTP.
**Não é violação:**
- Uma camada externa importando uma camada interna, mesmo pulando camadas (ex: um controller importando uma entidade).
- Importar a biblioteca padrão ou tipos puros na camada interna.
**Correção:** definir uma interface (port) na camada interna e implementá-la na externa; conectar as duas por injeção de dependência no ponto de montagem da aplicação.

## CLEAN-ENTITY · Entidades independentes de framework
**Gravidade padrão:** MÉDIA
**Detectar:**
- Entidades de domínio com anotações ou heranças de ORM e de serialização (`@Entity`, `@JsonProperty`, `models.Model`, `BaseModel` do ORM).
**Não é violação:**
- DTOs, schemas de API e modelos de persistência que ficam na camada de adapters ou infraestrutura: é lá que essas anotações devem estar.
**Correção:** separar o modelo de domínio do modelo de persistência e mapear um no outro no adapter.

## CLEAN-USECASE · Use cases sem detalhes de entrega
**Gravidade padrão:** MÉDIA
**Detectar:**
- Use cases que executam SQL, leem objetos de request/response HTTP ou devolvem objetos do framework.
- Regras de negócio dentro de controllers, middlewares, resolvers ou handlers de framework.
**Não é violação:**
- O controller validar o formato da entrada e converter dados (essa é a função dele).
**Correção:** mover a regra para um use case que recebe e devolve dados simples; o controller só traduz.
