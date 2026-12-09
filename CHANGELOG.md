# Changelog

## 0.4.0 — 2026-12-09

### Atenção ao atualizar
- O comando de entrada agora é `goodfella.cli.app:cli`. Reinstale o pacote (`pipx reinstall goodfella`) para que `goodfella --version` e `--help` funcionem.
- As regras embutidas foram reescritas em seções com ID. Regras suas em texto livre continuam funcionando.

### Regras e review
- Regras embutidas divididas em 17 seções com ID (`SOLID-SRP`, `GOD-CLASS`, `HEX-CORE`...). Cada seção traz gravidade padrão, como detectar, o que **não** é violação e a correção; cada arquivo diz a que código se aplica.
- Contradições entre regras corrigidas: Controller/Handler não são mais suspeitos na God Class, "dados primitivos" saiu do acoplamento, a regra de dependência da Clean Architecture aceita qualquer camada mais interna, e classe base abstrata/`isinstance` de validação não violam o LSP.
- O `/review` envia só as seções de regra encontradas pela busca (antes, os arquivos inteiros), liberando contexto para o código.
- Prompt de review reescrito: instruções positivas, escala de gravidade definida, exemplo de resposta e "nenhum problema" como resultado válido. A regra violada é citada pelo ID.
- Sinais de God Class agora medem também o tamanho da classe (mais de 500 linhas) e os parâmetros do construtor (7 ou mais), em 10 famílias de linguagem.
- O review não recebe mais o histórico do chat. O histórico guarda um resumo (veredito e uma linha por problema) e o chat continua vendo o código revisado.
- `/review` aceita pastas e globs (`/review src/`, `/review "src/**/*.py"`); acima de 20 arquivos pede confirmação.

### Regras por projeto
- Novos `/rule list`, `/rule disable`, `/rule enable` e `/rule remove`. Desative uma regra inteira ou só uma seção (`/rule disable SOLID-OCP`); fica em `.goodfella/config.toml`.

### Chat e terminal
- `@arquivo`, `@pasta/` e `@glob` incluem arquivos inteiros na pergunta.
- Tab completa comandos, caminhos e nomes de regras.
- Respostas renderizadas em Markdown durante o streaming.
- `goodfella --version` e `goodfella --help` não abrem mais o chat.
- Idioma das respostas configurável (`/setup`, `~/.goodfella_config` ou `.goodfella/config.toml`).

### Modelos e indexação
- `/setup` lista os modelos disponíveis no provedor; no Ollama oferece baixar o modelo com barra de progresso. A chave de API é pedida antes do modelo.
- O aviso de prompt maior que a janela de contexto vale também para a nuvem (inclusive no `/deep-review`). Janelas customizadas em `context_windows`.
- A indexação roda em segundo plano: o chat abre na hora. `/review` e comandos que escrevem no banco esperam a sincronização.
- O download do modelo de embeddings (~135 MB) na primeira execução mostra progresso.
- Lockfiles, código minificado e arquivos acima de 200 KB deixam de ser indexados e de entrar no `/deep-review`.

### Testes
- 418 testes (eram 306).
