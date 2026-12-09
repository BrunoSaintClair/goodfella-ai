# 🎩 Goodfella

**Strict Pair Programmer CLI** — Um assistente de IA focado estritamente em Engenharia de Software que atua como um Pair Programmer Rigoroso e Arquiteto de Software.

## O que é?

O Goodfella analisa códigos, detecta violações de princípios (SOLID, Clean Architecture, DDD, etc.) e sugere melhorias. Ele **não altera código diretamente** — apenas aconselha.

## Características

- 🔒 **Local-First** — Processamento padrão 100% local via Ollama
- ☁️ **Multi-Provedor** — Suporte a OpenAI, Anthropic, Gemini e DeepSeek (instalação opcional)
- 🧠 **RAG Inteligente** — Base vetorial embutida e leve (SQLite + embeddings ONNX locais)
- 📂 **Isolamento por Projeto** — Contextos independentes por diretório
- 💬 **Chat Interativo** — REPL fluido no terminal com Rich

## Instalação

A maneira recomendada de instalar o Goodfella globalmente na sua máquina é utilizando o **`pipx`** (que instala a CLI em um ambiente isolado, evitando o erro de ambiente gerenciado externamente no Linux/Mac):

```bash
pipx install goodfella
```

*Alternativamente, você pode instalar via pip tradicional:*
```bash
pip install goodfella
```

A instalação padrão é enxuta e já inclui tudo para o uso local com o **Ollama**. Os provedores em nuvem são opcionais, para que ninguém precise baixar os SDKs de serviços que não usa. Instale só o que for usar:

| Provedor | Com `pipx` | Com `pip` |
| :--- | :--- | :--- |
| OpenAI | `pipx inject goodfella langchain-openai` | `pip install "goodfella[openai]"` |
| DeepSeek | `pipx inject goodfella langchain-openai` | `pip install "goodfella[deepseek]"` |
| Anthropic | `pipx inject goodfella langchain-anthropic` | `pip install "goodfella[anthropic]"` |
| Gemini | `pipx inject goodfella langchain-google-genai` | `pip install "goodfella[gemini]"` |
| Todos | `pipx install "goodfella[all]"` | `pip install "goodfella[all]"` |

Se você escolher no `/setup` um provedor que não está instalado, o Goodfella avisa e mostra o comando acima.

## Uso

Para iniciar o assistente, basta rodar o comando na raiz do diretório do seu projeto:

```bash
goodfella
```

### Configurando o Provedor de IA (Local vs Cloud)

O Goodfella foi desenhado para ser **Local-First**. Por padrão, ele tentará se conectar ao **Ollama** rodando localmente na sua máquina (porta 11434). Essa é a recomendação para máxima privacidade, já que seu código nunca sai do seu computador.

**Como usar com o Ollama (Padrão):**
1. Certifique-se de que o Ollama está instalado e rodando no seu terminal (`ollama serve`).
2. Baixe o modelo padrão do Goodfella (Qwen 2.5 Coder, 1.5B — leve, roda sem GPU). Para análises melhores, use uma variante maior (ex: `qwen2.5-coder:7b`) e informe o nome no `/setup`:
   ```bash
   ollama pull qwen2.5-coder:1.5b
   ```
3. Rode o comando `goodfella` no seu projeto e a CLI se conectará automaticamente.

Se você não possui uma GPU forte ou se deseja análises arquiteturais mais profundas usando outros modelos, o Goodfella possui integrações nativas com a nuvem.

Como habilitar e usar provedores Cloud:

**Interativamente (via chat):**
Inicie o Goodfella normalmente e digite o comando `/setup`. Um menu interativo guiará você na escolha do provedor e na inserção segura da sua chave de API.

**Dica:** Uma vez dentro do assistente, utilize o comando `/status` para auditar rapidamente qual provedor de IA e modelo específico estão assumindo o controle das respostas no momento.

### Comandos Principais

| Comando | Descrição |
|---------|-----------|
| `/help` | Lista os comandos disponíveis |
| `/review [arquivos]` | Revisão estrita dos arquivos escolhidos, com as seções de regra mais relevantes (via RAG). Aceita arquivos, pastas e globs: `/review src/`, `/review "src/**/*.py"`. Sem argumentos, abre um menu |
| `/deep-review` | Envia **todo o repositório** + regras ativas ao provedor (Ollama ou nuvem). Mostra o tamanho estimado, avisa se passar da janela de contexto do modelo e pede confirmação |
| `/setup` | Configura provedor, chave de API, modelo (lista os modelos disponíveis; no Ollama, oferece o `pull`) e idioma das respostas |
| `/status` | Provedor, modelo, janela de contexto, idioma, andamento da indexação e regras desativadas |
| `/refresh` | Sincroniza o banco vetorial com os arquivos do projeto |
| `/rebuild` | Reconstrói o banco vetorial do zero |
| `/rule add` | Adiciona regra ou anti-pattern customizado (local ou global) |
| `/rule list` | Lista as regras, os IDs das seções e o que está ativo no projeto |
| `/rule disable <nome\|ID>` | Desativa neste projeto uma regra inteira (`/rule disable ddd`) ou só uma seção (`/rule disable SOLID-OCP`). `/rule enable` reativa |
| `/rule remove <nome>` | Apaga uma regra local ou global (as embutidas só podem ser desativadas) |
| `/clear` | Limpa a tela do terminal |
| `/reset` | Apaga o histórico de conversa do projeto |
| `/exit`, `/quit` | Encerrar e salvar histórico |

No chat, `@arquivo` inclui o arquivo inteiro na pergunta (também vale `@pasta/` e `@"glob"`): `por que @src/app.py importa o banco?`. Depois de um `/review`, os arquivos revisados continuam disponíveis ao chat até o próximo review ou `/reset`, para perguntas como "como ficaria a correção do problema 2?".

**Tab** completa comandos, caminhos (no `/review` e depois de `@`) e nomes de regras.

Na linha de comando: `goodfella --version` e `goodfella --help`.

### Regras

As regras embutidas (SOLID, Clean Architecture, Hexagonal, DDD, God Class, Acoplamento, Domínio Anêmico) são divididas em seções com ID (ex: `SOLID-SRP`, `GOD-CLASS`). Cada seção traz a gravidade padrão, como detectar, o que **não** é violação e a correção; cada arquivo diz a que código se aplica. O review cita a regra violada pelo ID.

Regras próprias são arquivos Markdown em `~/.goodfella_rules/` (globais) ou `.goodfella/rules/` (do projeto); anti-patterns ficam numa subpasta `anti_patterns/`. Texto livre funciona; para buscar e desativar por seção, use o mesmo formato:

```markdown
# Minha Regra
**Aplica-se a:** ...
**Não se aplica a:** ...

## MINHA-REGRA · Nome curto
**Gravidade padrão:** MÉDIA
**Detectar:** ...
**Não é violação:** ...
**Correção:** ...
```

### Configuração

- Provedor, modelos e chaves: `~/.goodfella_config` (JSON). Use `ollama_num_ctx` (padrão `8192`) para ajustar a janela de contexto do Ollama.
- Idioma das respostas: `"language"` no `~/.goodfella_config` (o `/setup` pergunta; padrão `português`).
- Janela de contexto: o Goodfella conhece a das famílias de modelo mais comuns e avisa quando um prompt não cabe. Para outro modelo, informe-a em `"context_windows": {"nome-do-modelo": 32000}`.
- Por projeto: `.goodfella/config.toml` guarda as regras desativadas (`[rules] disabled = [...]`, escrito pelo `/rule disable`) e pode sobrepor o idioma (`language = "English"`).
- Embeddings do RAG: por padrão usa o modelo ONNX multilíngue `multilingual-e5-small` (~135 MB), que é **baixado da internet na primeira execução**, com barra de progresso, para `~/.cache/goodfella/models` (depois funciona offline). Por ser multilíngue, perguntas em português encontram código escrito em inglês. Para usar o Ollama no lugar dele, rode `ollama pull nomic-embed-text` e configure `"embedding": {"provider": "ollama", "model": "nomic-embed-text"}`. Cada configuração usa uma coleção própria; use `/refresh` após trocar.
- Indexação: roda em segundo plano ao abrir o chat; `/review` e os comandos que escrevem no banco esperam ela terminar. Lockfiles (`package-lock.json`, `pnpm-lock.yaml`...), código minificado (`*.min.js`) e arquivos acima de 200 KB não são indexados nem entram no `/deep-review`.
- Chaves de API: podem vir de variáveis de ambiente (`OPENAI_API_KEY`, `GEMINI_API_KEY`/`GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`), que têm precedência sobre o arquivo. O `~/.goodfella_config` é gravado com permissão `0600`.
- Logs: falhas recuperáveis (RAG indisponível, arquivos ilegíveis, histórico corrompido) são registradas em `.goodfella/goodfella.log` do projeto.
- Limite de indexação: `max_index_files` (padrão `5000`).

## Stack Técnica

- **Python** + **uv**
- **LangChain** — Orquestração de IA
- **SQLite + NumPy** — Banco vetorial embutido (busca exata por similaridade de cosseno)
- **ONNX Runtime** — Embeddings locais
- **Rich** — Interface de terminal
- **Ollama** — LLM local (padrão)

## Licença

Proprietary / All Rights Reserved

O código-fonte é disponibilizado apenas para visualização e fins educacionais. É estritamente proibido modificar, distribuir, sublicenciar ou utilizar este projeto (ou qualquer parte dele) para fins comerciais sem autorização prévia por escrito.
