# SOLID

**Aplica-se a:** classes e módulos que concentram comportamento (serviços, entidades, componentes reutilizáveis).
**Não se aplica a:** scripts curtos, arquivos de configuração, código gerado, testes e funções utilitárias isoladas. Não cite SOLID só porque o código poderia ser "mais abstrato": aponte apenas quando o problema já atrapalha mudar ou testar o código.

## SOLID-SRP · Responsabilidade Única
**Gravidade padrão:** MÉDIA
**Princípio:** um módulo deve ter um só motivo para mudar, isto é, servir a um único ator (quem pede mudanças nele).
**Detectar:**
- A mesma classe valida, persiste e formata saída (ex: `calcular_salario()`, `gerar_relatorio()` e `salvar_no_banco()` juntos).
- Métodos que não compartilham atributos nem colaboradores entre si.
**Não é violação:**
- Uma função de orquestração que chama vários colaboradores (coordenar é uma responsabilidade).
- Uma classe pequena com poucos métodos relacionados, mesmo que toque em I/O.
**Correção:** extrair cada responsabilidade numa classe ou módulo próprio e orquestrar por composição.

## SOLID-OCP · Aberto/Fechado
**Gravidade padrão:** BAIXA
**Princípio:** comportamento novo deve entrar sem alterar código existente.
**Detectar:**
- Cadeias de `if/elif` ou `switch` sobre um *tipo* ou *variante* que já cresceram e continuarão crescendo a cada novo caso (ex: um ramo por provedor, por formato, por comando).
**Não é violação:**
- Um `if/elif` curto (até 3 ou 4 ramos) sobre valores estáveis, ou que decide fluxo e não tipo.
- Validação de entrada com vários `if`.
**Correção:** trocar a cadeia por um dicionário/registro de estratégias, polimorfismo ou plugins.

## SOLID-LSP · Substituição de Liskov
**Gravidade padrão:** ALTA
**Princípio:** uma subclasse deve funcionar em qualquer lugar onde a classe base funciona.
**Detectar:**
- Subclasse concreta que sobrescreve um método herdado para lançar exceção ou não fazer nada.
- Subclasse que exige pré-condições mais fortes ou devolve resultados mais fracos que a base.
- Código que checa o tipo concreto de uma subclasse para decidir como chamar a hierarquia.
**Não é violação:**
- Classe base abstrata (ABC, Protocol, interface) com `raise NotImplementedError` nos métodos a implementar.
- `isinstance` para validar entrada externa (JSON, configuração, argumentos) ou para tratar tipos sem hierarquia comum.
**Correção:** rever a hierarquia; preferir composição a herança quando a subclasse não honra o contrato.

## SOLID-ISP · Segregação de Interfaces
**Gravidade padrão:** BAIXA
**Princípio:** nenhum cliente deve depender de métodos que não usa.
**Detectar:**
- Interface ou classe abstrata com muitos métodos (15 ou mais), onde cada implementação usa poucos.
- Implementações concretas com vários métodos vazios ou que só lançam exceção.
**Não é violação:**
- Uma classe concreta com muitos métodos (isso é avaliado por SRP ou God Class, não ISP).
**Correção:** dividir a interface em interfaces menores, uma por grupo de clientes.

## SOLID-DIP · Inversão de Dependência
**Gravidade padrão:** MÉDIA
**Princípio:** regras de negócio não devem depender de detalhes de infraestrutura; ambos dependem de abstrações.
**Detectar:**
- Regra de negócio que instancia infraestrutura concreta dentro de si (ex: `self.repo = MySQLRepository()`), impedindo testar sem banco, rede ou disco.
**Não é violação:**
- O ponto de montagem da aplicação (main, factory, composition root) instanciar classes concretas: é o lugar certo para isso.
- Usar a biblioteca padrão ou bibliotecas puras (ex: `json`, `datetime`, `re`).
- Um script ou CLI pequena que chama a biblioteca diretamente, sem regra de negócio a proteger.
**Correção:** receber a dependência pelo construtor, tipada por uma interface ou Protocol.
