# 🎙️ Python Jarvis

[![GitHub Release](https://img.shields.io/github/v/release/Leturnos/python-jarvis?color=blue&label=Vers%C3%A3o%20Mais%20Recente)](https://github.com/Leturnos/python-jarvis/releases/latest)
[![Windows](https://img.shields.io/badge/Plataforma-Windows%2010%20%7C%2011-0078D6?logo=windows)](https://github.com/Leturnos/python-jarvis)

Um assistente de voz leve e focado em produtividade para Windows. Diga **"Hey Jarvis"** ou aperte **`Ctrl + Shift + P`** para abrir aplicativos, automatizar comandos de terminal, tocar playlists no Spotify ou consultar ferramentas rápidas sem tirar a mão do que você está fazendo.

---

## ⚡ Comece em 3 minutos (Sem programar)

1. **Baixe a última versão:** acesse **[Releases](https://github.com/Leturnos/python-jarvis/releases/latest)** e baixe o arquivo **`Jarvis-windows-x64.zip`**.
2. **Extraia e execute:** extraia o `.zip` para uma pasta (ex.: `C:\Programas\Jarvis\`) e abra o **`Jarvis.exe`**.
3. **Configure sua chave de IA:** na primeira execução, o Jarvis abre direto em **Configurações → 🧠 IA**. Escolha seu provedor (Gemini, OpenAI, Anthropic, DeepSeek ou OpenRouter) e cole sua chave de API — ela é salva de forma segura no Gerenciador de Credenciais do Windows (*Keyring*).
4. **Pronto!** O ícone fica na bandeja do Windows (perto do relógio). Diga **"Hey Jarvis"** (ou segure `Ctrl + Alt` no Push-to-Talk) ou aperte **`Ctrl + Shift + P`** para digitar comandos na Paleta de Comandos.

> ⚠️ **Aviso do Windows SmartScreen:** por ser um projeto open-source sem certificado pago de assinatura, o Windows pode exibir um aviso na primeira execução. Clique em **"Mais informações" → "Executar assim mesmo"**.

---

## ✨ Principais recursos

- **Interface 100% em Português (🇧🇷):** painel Fluent Design, menu da bandeja, notificações híbridas e histórico de auditoria.
- **Ativação flexível:** escolha entre palavra de ativação (*"Hey Jarvis"*), Push-to-Talk (`hold` ou `toggle`), modo híbrido ou apenas teclado.
- **Voz rápida, interrompível e personalizável:** Speech-to-Text local com `faster-whisper` + filtro VAD, síntese de voz oração por oração e pacotes neurais opcionais (incluindo *J.A.R.V.I.S. Mark III* e *F.R.I.D.A.Y. Mark L*).
- **Multi-Provedor de IA:** suporte a **Google Gemini**, **OpenAI**, **Anthropic**, **DeepSeek** e **OpenRouter** com fallback automático.
- **Spotify inteligente (🎵):** abre músicas, artistas ou playlists por humor e aciona o play automaticamente na interface do Spotify.
- **Modo Gamer / Tela Cheia:** suspende automaticamente quando detecta jogos ou vídeos em tela cheia.
- **Segurança integrada:** bloqueia ações destrutivas críticas e pede confirmação na tela antes de executar comandos de risco.
- **Atualizações automáticas:** verifica novas versões no GitHub Releases com checagem SHA-256 e instala pelo próprio painel.

---

## 💬 Exemplos de comandos

| Categoria | Exemplos do que dizer ou digitar |
| :--- | :--- |
| **Mídia & Spotify** | *"Toca Linkin Park no Spotify"*, *"Coloca uma música para focar"*, *"Pausar música"* |
| **Clima & Finanças** | *"Vai chover hoje em São Paulo?"*, *"Quanto está o dólar?"*, *"Cotação de PETR4"* |
| **Dev, Git & Portas** | *"Como está o git status?"*, *"O que está rodando na porta 3000?"*, *"Libera a porta 8080"* |
| **Notas, Agenda & Timers** | *"Anota que preciso revisar o PR"*, *"O que tenho agendado hoje?"*, *"Marca um timer de 15 minutos"* |
| **Busca & YouTube** | *"Pesquisa novidades do Python 3.13"*, *"Busca no YouTube lo-fi para estudar"* |
| **Controle do Jarvis** | *"Jarvis, ir dormir"*, *"Silenciar"*, *"Faz de novo"*, *"Salvar como macro"* |

---

## ⚙️ Personalização rápida

Abra o **Painel do Jarvis** clicando no ícone da bandeja e navegue pelas **5 sub-abas de Configurações**:

- **🖥️ Tela:** posição dos avisos/HUD na tela, estilo de notificações, atalhos globais (`Ctrl + Alt`, `Ctrl + Shift + P`), suspensão em tela cheia e confirmação para ações de risco.
- **🎙️ Voz:** escolha de microfone, calibração guiada, sensibilidade do wake word, pacotes de voz neurais, velocidade/volume e efeitos sonoros.
- **🧠 IA:** provedor ativo, chaves de API no Keyring, nível de proatividade e frases personalizadas de resposta.
- **🧩 Mídia/Tools:** provedor de busca web (DuckDuckGo ou Tavily), cidade padrão do clima, pasta do cofre Obsidian/notas, link `.ics` da agenda e acesso direto ao **`playlists.json`** (*Editar*, *Abrir pasta* e *Restaurar padrão*).
- **🔄 Sistema:** perfil de desempenho (Auto / Econômico / Balanceado / Máxima Performance), iniciar com o Windows e verificação/instalação de atualizações.

### 📂 Onde seus dados ficam salvos
- **Modo padrão (`%APPDATA%\Jarvis`):** configurações (`config.yaml`), histórico (`history.db`), cache (`llm_cache.db`), playlists (`data/media/playlists.json`), plugins customizados (`plugins/`) e logs ficam preservados entre atualizações.
- **Modo portátil (`portable.flag`):** crie um arquivo vazio chamado `portable.flag` na mesma pasta do `Jarvis.exe` para manter tudo dentro da própria pasta do programa.
- **Plugins YAML customizados:** na aba **Plugins**, clique no ícone de pasta para criar comandos em YAML sem programar (com suporte a variáveis de ambiente e recarregamento com 1 clique). Veja mais no [Guia de Mídia](./data/media/README.md).

---

## 💻 Modo Desenvolvedor & Build

O projeto usa Python 3.13+ e **`uv`**:

```powershell
uv sync
uv run main.py
```

Para gerar o executável portátil (`dist/Jarvis/Jarvis.exe`) e o pacote `dist/Jarvis-windows-x64.zip`:

```powershell
uv run python scripts/build_exe.py
```

Para detalhes arquiteturais internos:
- 🧠 [Visão Consolidada & Fluxo](./docs/architecture/jarvis_architecture_and_flow.md)
- 📚 [Índice Completo da Documentação](./docs/README.md)

---
*Desenvolvido para automatizar sua rotina no Windows com voz, velocidade e segurança.*
