# Anti-Pattern: God Class

**Aplica-se a:** classes em qualquer linguagem orientada a objetos.
**Não se aplica a:** arquivos com várias funções soltas (avalie a coesão do módulo, não God Class), classes geradas por ferramentas e classes de teste.

## GOD-CLASS · Classe que concentra responsabilidades demais
**Gravidade padrão:** ALTA quando há 2 ou mais sinais quantitativos; MÉDIA com 1 sinal e baixa coesão.
**Sinais quantitativos:**
- Classe com mais de 500 linhas
- Mais de 20 métodos públicos
- Importa 10+ módulos/pacotes distintos
- Construtor com 7+ parâmetros
**Sinais qualitativos (só contam junto com um sinal quantitativo):**
- Grupos de métodos que não compartilham atributos entre si (baixa coesão).
- Comentários dividindo a classe em seções de assuntos diferentes (`# === Pagamento ===`, `# === E-mail ===`).
- Nome genérico que não diz o que a classe faz: `Manager`, `Helper`, `Utils`, `Processor`.
**Não é violação:**
- Muitos métodos curtos e coesos sobre o mesmo dado (ex: um Value Object rico, um cliente de API com um método por endpoint).
- Controllers, handlers e adapters: esses nomes são legítimos (ver Hexagonal). Avalie o tamanho e a coesão, não o nome.
**Exemplo:**
```python
class OrderManager:
    def create_order(self): ...
    def validate_payment(self): ...
    def send_email(self): ...
    def generate_pdf(self): ...
    def sync_with_erp(self): ...
```
**Correção:** agrupar os métodos por dado e por motivo de mudança, extrair cada grupo numa classe e compor as classes menores. Princípios relacionados: SOLID-SRP (principal), SOLID-OCP.
