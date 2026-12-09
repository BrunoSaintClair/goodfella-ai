# Arquitetura Hexagonal (Ports & Adapters)

**Aplica-se a:** projetos que declaram ports e adapters (pastas ou nomes como `ports/`, `adapters/`, `core/`, `*Port`, `*Adapter`).
**Não se aplica a:** scripts, CLIs pequenas e bibliotecas sem fronteira de I/O a isolar. Não critique um projeto por não usar a arquitetura hexagonal.

## HEX-CORE · O núcleo não conhece adapters
**Gravidade padrão:** ALTA
**Princípio:** o núcleo da aplicação fala com o mundo externo só por ports (interfaces) que ele mesmo define. Adapters importam o núcleo; o núcleo nunca importa adapters.
- **Ports de entrada (driving):** o que o mundo externo chama no núcleo (ex: `PlaceOrder`).
- **Ports de saída (driven):** o que o núcleo precisa do mundo externo (ex: `OrderRepository`, `NotificationSender`).
- **Adapters de entrada:** controller REST, handler de CLI, consumer de fila e resolver GraphQL são adapters legítimos.
- **Adapters de saída:** `PostgresOrderRepository`, `SmtpNotificationSender`.
**Detectar:**
- Módulo do núcleo importando um adapter ou um framework (Flask, Django, Spring, SDK de nuvem).
- Port de saída definido na pasta de infraestrutura em vez do núcleo.
- Use case que instancia um adapter concreto.
**Não é violação:**
- O ponto de montagem da aplicação importar e conectar núcleo e adapters.
**Correção:** criar o port no núcleo, mover a implementação para um adapter e injetá-la pelo construtor.

## HEX-ADAPTER · Adapters só traduzem
**Gravidade padrão:** MÉDIA
**Detectar:**
- Regra de negócio (cálculos, decisões, validações de domínio) dentro de controllers, handlers ou repositórios.
**Não é violação:**
- Validar formato da entrada, converter tipos, mapear erros para códigos HTTP ou mensagens de CLI.
**Correção:** mover a decisão para o núcleo; o adapter só converte dados de e para o formato externo.
