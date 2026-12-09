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
| `/review [arquivos]` | Revisão estrita de Clean Architecture/SOLID dos arquivos escolhidos, usando as regras via RAG |
| `/deep-review` | Envia **todo o repositório** + regras ao provedor ativo (Ollama ou nuvem). Pede confirmação e, em nuvem, pode gerar custo alto; em modelos locais pequenos o contexto pode ser insuficiente |
| `/setup` | Assistente de configuração de provedor (Ollama, OpenAI, Gemini, Anthropic, DeepSeek), modelo e chave de API |
| `/status` | Saúde do sistema e provedor ativo |
| `/refresh` | Sincroniza o banco vetorial com os arquivos do projeto |
| `/rebuild` | Reconstruir banco vetorial do zero |
| `/rule add` | Adicionar regra ou anti-pattern customizado (local ou global) |
| `/clear` | Limpa a tela do terminal |
| `/reset` | Apaga o histórico de conversa do projeto |
| `/exit`, `/quit` | Encerrar e salvar histórico |

### Configuração

- Provedor, modelos e chaves: `~/.goodfella_config` (JSON). Use `ollama_num_ctx` (padrão `8192`) para ajustar a janela de contexto do Ollama.
- Embeddings do RAG: por padrão usa o modelo ONNX `all-MiniLM-L6-v2` (~90 MB), que é **baixado da internet na primeira execução** para `~/.cache/chroma` (depois funciona offline; quem já o tinha baixado não baixa de novo). Para ficar 100% local e com melhor suporte a português, rode `ollama pull nomic-embed-text` e configure `"embedding": {"provider": "ollama", "model": "nomic-embed-text"}`. Cada configuração usa uma coleção própria; use `/refresh` após trocar.
- Chaves de API: podem vir de variáveis de ambiente (`OPENAI_API_KEY`, `GEMINI_API_KEY`/`GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`), que têm precedência sobre o arquivo. O `~/.goodfella_config` é gravado com permissão `0600`.
- Logs: falhas recuperáveis (RAG indisponível, arquivos ilegíveis, histórico corrompido) são registradas em `.goodfella/goodfella.log` do projeto.
- Limite de indexação: `max_index_files` (padrão `5000`).
- Regras globais: `~/.goodfella_rules/` · regras do projeto: `.goodfella/rules/`.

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
