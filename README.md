# 🎙️ Python Jarvis

[![GitHub Release](https://img.shields.io/github/v/release/Leturnos/python-jarvis?color=blue&label=Vers%C3%A3o%20Mais%20Recente)](https://github.com/Leturnos/python-jarvis/releases/latest)
[![Windows](https://img.shields.io/badge/Plataforma-Windows%2010%20%7C%2011-0078D6?logo=windows)](https://github.com/Leturnos/python-jarvis)

Um assistente virtual leve e eficiente para Windows, focado em automatizar suas tarefas do dia a dia. Com ele, você prepara seu ambiente de trabalho ou roda scripts apenas usando a voz ou o teclado.

Chega de clicar dezenas de vezes para começar a trabalhar. Diga "Hey Jarvis", peça o que precisa, e ele faz por você.

## ✨ O que ele faz?

- **Interface e Menus em Português (🇧🇷):** Toda a experiência de uso (menu da bandeja, painel de status, histórico e notificações) foi desenhada em português brasileiro fluído e natural.
- **Onboarding Gráfico Sem Atrito (🔑):** Se for sua primeira vez e ainda não houver chave de API configurada, o Jarvis não quebra silenciosamente: ele abre a tela de Configurações com orientações claras para você salvar sua chave direto no Gerenciador de Credenciais do Windows (Keyring).
- **Ativação Inteligente (🎙️):** Você escolhe como o Jarvis deve te ouvir. Ele pode ficar sempre atento à frase "Hey Jarvis", funcionar apenas quando você aperta uma tecla (Push-to-Talk), ou ambos!
- **Reconhecimento de Voz com Filtro VAD (🛡️):** O motor de Speech-to-Text (`faster-whisper`) utiliza filtragem Silero VAD integrada, eliminando alucinações e palavras fantasmas geradas por ruídos de fundo, cliques ou respiração.
- **Endurecimento Acústico e Robustez de Fala (🎧):** Priming contextual via `initial_prompt` dinâmico no Whisper (termos do ecossistema e palavras de confirmação), normalização fonética de homófonos para jargões de desenvolvimento e produtividade (incluindo portas faladas como "porta três mil" -> `porta 3000`), além de tolerância fonética calibrada no LLM com guardrails anti-alucinação.
- **Resposta por Voz Instantânea e Interrompível (⚡):** O sintetizador de fala (TTS) processa o texto oração por oração em tempo real e interrompe a fala imediatamente se você acionar a palavra de ativação ou o Push-to-Talk.
- **Pacotes de Voz Neurais Opcionais & Personas (🗣️):** Além da voz padrão do Windows (`0 MB`), escolha e baixe com 1 clique vozes neurais masculinas e femininas em Português (incluindo **J.A.R.V.I.S. — Mark III** e **F.R.I.D.A.Y. — Mark L** com filtros acústicos holográficos em tempo real), verifique o peso de cada modelo em colunas alinhadas, personalize as falas de cada etapa (*Ao Ativar*, *Ao Concluir Tarefa*, *Quando Não Ouvir* e *Quando Não Entender*) com kits temáticos rápidos e use o botão **🧹 Enxugar** para remover pacotes não utilizados.
- **Controle de Mídia Inteligente (Spotify 🎵):** Diga ao Jarvis para tocar um artista, música ou playlist. Ele trará o Spotify para o primeiro plano e usará inteligência visual (OpenCV) para localizar e clicar nos botões corretos na tela, iniciando a música instantaneamente. Veja o [Guia de Configuração de Mídia](./data/media/README.md) para aprender a cadastrar suas playlists favoritas.
- **Respostas Diretas e Ferramentas Dinâmicas (🌦️ 📈 🛠️):** Pergunte sobre o tempo ("vai chover hoje em Itamonte?"), cotações ("como está PETR4?"), portas de desenvolvimento ("o que está rodando na porta 3000?"), notas e Obsidian ("anota que preciso revisar o PR"), calendário ("o que tenho agendado hoje?"), clipboard ("o que copiei?"), timers ("marca 25 minutos") ou vídeos ("busca no YouTube lo-fi"). O Jarvis consulta ferramentas especializadas nativas e responde com precisão.
- **Modo Gamer e Reunião (Auto-Suspend):** O Jarvis é educado. Se ele perceber que você está jogando ou em uma apresentação (tela cheia), ele entra em suspensão automaticamente para não te interromper.
- **Entende seu jeito de falar (IA Multi-Provedor):** Não precisa decorar comandos rígidos. Fale naturalmente com suporte a Google Gemini, OpenAI, Anthropic, DeepSeek e OpenRouter.
- **Paleta de Comandos (⌨️):** Falar alto nem sempre é o ideal. Aperte `Ctrl + Shift + P` (ou pelo menu da bandeja) a qualquer momento para abrir uma barra de pesquisa rápida na tela e execute suas automações silenciosamente.
- **Aprende Novas Habilidades (Plugins YAML):** Ensinar algo novo para o Jarvis é tão fácil quanto escrever uma receita de bolo em um arquivo de texto.
- **Invisível e Seguro:** Roda silenciosamente na bandeja do Windows (System Tray) e possui um sistema de segurança que bloqueia ou pede confirmação antes de executar ações perigosas.
- **Controle de Descanso:** Você pode dizer "Jarvis, ir dormir" e ele descarregará os modelos pesados da memória para economizar energia do seu PC, ficando em modo de espera até que você o acorde manualmente.

### 🧠 Comandos de Sistema e Conversação
Exemplos de como usar as capacidades de memória, ferramentas e controle:
- **Clima e Previsão**: "Vai chover hoje em Itamonte?", "Como está o tempo em São Paulo?".
- **Cotações e Mercado**: "Qual a cotação da Apple hoje?", "Como está o dólar?".
- **Portas e Processos Dev**: "O que está rodando na porta 3000?", "Libera a porta 8080".
- **Notas e Obsidian**: "Anota que preciso refatorar a autenticação", "Lê minhas notas de hoje".
- **Agenda e Compromissos**: "Quais meus compromissos de hoje?", "O que tenho agendado amanhã?".
- **Área de Transferência**: "O que tem no meu clipboard?", "Analisa esse texto que copiei".
- **Timers e Pomodoro**: "Marca um timer de 15 minutos", "Inicia 25 minutos de pomodoro".
- **Busca no YouTube**: "Busca no YouTube tutorial de uv", "Toca lo-fi no YouTube".
- **Descansar/Silenciar**: "Jarvis, ir dormir", "Silenciar", "Parar de ouvir".
- **Repetir último comando**: "Faz de novo", "De novo".
- **Salvar como macro**: "Salvar como macro", "Gravar sequência", "Salve isso".

## 📋 Pré-requisitos

1. **Sistema Operacional:** Windows 10 ou 11.
2. **Terminal (Opcional):** Suporte nativo para o [Warp](https://www.warp.dev/), mas funciona com qualquer aplicação.
3. **Microfone:** Qualquer microfone padrão conectado ao PC.

## 🛠️ Como Baixar e Usar

### ⚡ Para Usuários (Download Rápido sem Programar)

Se você quer apenas usar o Jarvis no seu dia a dia sem precisar instalar Python ou configurar código:

1. **Acesse as Releases:** Na barra lateral direita desta página no GitHub, clique na seção **[Releases](https://github.com/Leturnos/python-jarvis/releases/latest)** (ou acesse diretamente a [Última Release](https://github.com/Leturnos/python-jarvis/releases/latest)).
2. **Baixe o Arquivo:** Na seção **Assets** no final da página da release, clique em `Jarvis-windows-x64.zip` para fazer o download.
3. **Extraia o ZIP:** Clique com o botão direito no arquivo baixado e selecione **"Extrair Tudo..."** para a pasta de sua preferência (por exemplo, `C:\Programas\Jarvis\` ou dentro da sua pasta de usuário).
4. **Abra o Jarvis:** Entre na pasta extraída e dê dois cliques no executável `Jarvis.exe`.
5. **Configuração Inicial:** Na primeira execução, o Jarvis abrirá automaticamente a tela de **Configurações** para você escolher seu provedor de IA favorito (como Google Gemini, OpenAI, Anthropic, DeepSeek, etc.) e salvar sua chave de API com segurança no Gerenciador de Credenciais do Windows.
6. **Pronto!** O Jarvis ficará ativo e silencioso na bandeja do Windows (perto do relógio). Você já pode falar "Hey Jarvis" ou pressionar `Ctrl + Shift + P` para usar a paleta de comandos.

> 💡 **Atualizações Automáticas:** Uma vez instalado, o próprio Jarvis avisa quando houver novas versões e atualiza automaticamente pelo painel de Configurações!

---

### 💻 Para Desenvolvedores (Modo Desenvolvimento)

O projeto utiliza o gerenciador de pacotes rápido `uv`.

1. **Instale as dependências:**
   ```bash
   uv sync
   ```

2. **Dê vida ao assistente:**
   ```bash
   uv run main.py
   ```

O Jarvis vai aparecer na sua bandeja do Windows (perto do relógio). Se for a primeira inicialização e você ainda não configurou uma chave de API, o Jarvis abrirá automaticamente a aba de **Configurações** para você salvar a chave do seu provedor favorito (`Gemini`, `OpenAI`, `Anthropic`, `DeepSeek` ou `OpenRouter`) de forma segura com um clique!

### 📦 Gerando o Executável (.exe) Portátil
Você pode empacotar o Jarvis em um executável autônomo do Windows (sem console preta de terminal, inicialização rápida e todos os modelos de áudio embutidos):

```bash
uv run python scripts/build_exe.py
```

O bundle completo será gerado em `dist/Jarvis/Jarvis.exe` e o pacote compactado em `dist/Jarvis-windows-x64.zip`.

#### 💾 Persistência de Dados e Modo Portátil (`portable.flag`)
- **Padrão (%APPDATA%):** Para que você possa atualizar o executável para novas versões sem nunca perder seus dados ou ter que reconfigurar caminhos, o Jarvis armazena seu `config.yaml`, bancos de dados (`history.db`, `llm_cache.db`), preferências e logs em `%APPDATA%\Jarvis`. No primeiro boot, o `config.yaml` de fábrica é semeado automaticamente para o seu perfil.
- **Acesso Rápido:** Você pode abrir o `config.yaml` diretamente no seu editor padrão ou navegar até a pasta de configuração clicando nos botões de documento e pasta no canto superior da aba **Configurações**.
- **Modo Portátil (`portable.flag`):** Se você prefere rodar o Jarvis de forma 100% isolada e autocontida (ex: em um pendrive ou pasta dedicada) sem gravar nada no seu Windows, basta criar um arquivo vazio chamado `portable.flag` na mesma pasta do executável `Jarvis.exe`. O Jarvis identificará a flag no boot e manterá todas as configurações, bancos e logs na própria pasta local.

#### 🔄 Atualizações Automáticas (Auto-Updater)
O Jarvis possui um sistema de atualização integrado com o GitHub Releases:
- **Verificação Leve no Boot:** Checa novidades em segundo plano a cada 2 horas (`check_interval_hours: 2.0`), com intervalo mínimo de 24 horas entre notificações repetidas da mesma versão (`notification_cooldown_hours: 24.0`).
- **Verificação de Integridade (SHA-256):** Antes de extrair ou substituir arquivos, o atualizador valida o host HTTPS (incluindo redirecionamentos do GitHub) e confere o hash do pacote com `SHA256SUMS.txt`.
- **Respeito ao Usuário:** As opções *"Lembrar Mais Tarde"* (adiamento por 24h) e *"Ignorar Esta Versão"* garantem que você nunca seja interrompido durante seu fluxo de trabalho.
- **Verificação Manual:** A qualquer momento, acesse a aba **Configurações → Sistema** no Painel do Jarvis para conferir novidades e atualizar com um clique.

> ⚠️ **Aviso do Windows SmartScreen:** Por ser um projeto open-source sem certificado pago de assinatura Authenticode, o Windows pode exibir um aviso na primeira execução do `Jarvis.exe`. Clique em **"Mais informações" → "Executar assim mesmo"**.

## ⚙️ Configurando o Jarvis

Nós separamos as coisas para facilitar sua vida. Existem três formas principais de personalizar o Jarvis:

1. **Pela Própria Interface Gráfica (Recomendado):**
   Abra o **Painel do Jarvis** clicando com o botão direito no ícone da bandeja e escolhendo **Exibir Painel** (ou dois cliques no ícone). Na aba **Configurações**:
   - Escolha o provedor de IA ativo (`Gemini`, `OpenAI`, `Anthropic`, `DeepSeek` ou `OpenRouter`).
   - Digite ou cole sua chave de API e clique em **Salvar Chave** (ela será guardada criptografada no Windows Credential Manager / Keyring).
   - Escolha a **Voz / Persona do Assistente** (incluindo J.A.R.V.I.S. Mark III, F.R.I.D.A.Y. Mark L ou vozes neurais de estúdio), ajuste velocidade/volume, limpe pacotes não usados e personalize as frases faladas em cada etapa.
   - Ajuste o perfil de desempenho de acordo com seu hardware.
   - Configure sua **Localização** (cidade padrão para previsão do tempo) com atualização em tempo real.
   - Abra o arquivo `config.yaml` no seu editor ou abra a pasta no Explorer com um clique nos botões do cabeçalho.

2. **Arquivo `.env` (Opcional - Migração Automática):**
   Se preferir variáveis de ambiente, copie `.env.example` para `.env` e defina suas chaves (ex: `GEMINI_API_KEY`, `OPENAI_API_KEY`, etc.). Ao iniciar, o Jarvis detecta a chave e a migra automaticamente para o Keyring seguro do Windows, permitindo que você remova o segredo do arquivo de texto por segurança.

3. **Arquivo `config.yaml` (Ajustes de Motor):**
   Aqui você mexe na "mecânica" do Jarvis.
   - **Ativação de Voz (`voice_activation`):**
     - `mode`: Escolha entre `hybrid` (Frase + Tecla), `push_to_talk` (Apenas tecla), `always_listening` (Apenas frase) ou `disabled`.
     - `push_to_talk`: Configure a tecla (ex: `ctrl+alt`) e se quer segurar para falar (`hold`) ou apenas um toque (`toggle`).
     - `auto_suspend`: Ative o `fullscreen: true` para o Jarvis silenciar automaticamente em jogos ou vídeos em tela cheia.
   - **Paleta de Comandos (`command_palette`):** Configure a tecla de atalho global para a paleta (padrão: `ctrl+shift+p`).
   - **Comportamento da IA (`ai`):**
     - `proactivity`: Escolha `objective` (padrão: respostas curtas, diretas e naturais) ou `proactive` (sugere recomendações úteis e práticas).
   - **Cérebro do Jarvis (`llm`):**
     - `active_provider`: Escolha entre `gemini`, `openai`, `anthropic`, `deepseek` ou `openrouter`.
   - **Localização Padrão (`tools.weather.default_city`):**
     - Defina sua cidade padrão para consultas de clima (ex: `São Paulo`).
   - **Voz do Jarvis (`tts`):** No campo `voice_keyword`, coloque parte do nome da voz que você tem instalada no Windows (ex: "maria", "zira", "david"). Se ele não encontrar a que você pediu, ele tentará usar uma voz em Português automaticamente.

4. **Pasta de Plugins do Usuário (Ensinando novas habilidades):**
   Esqueça código complexo. Clique no botão de **pasta** no canto superior direito da aba **Plugins** para abrir sua pasta dedicada de plugins (`%APPDATA%\Jarvis\plugins` no executável instalado ou `custom_plugins/` em modo desenvolvimento/portátil — preservada em todas as atualizações). Para ensinar o Jarvis a abrir seu projeto favorito (ou sobrescrever um plugin padrão usando o mesmo `id`), crie um arquivo YAML como `meu_projeto.yaml`:

   ```yaml
   id: "meu_projeto"
   name: "Meu Projeto"
   commands:
     - intent: "abrir_projeto_frontend"
       description: "Inicia o servidor e abre o VS Code"
       risk_level: "safe"
       actions:
         - type: "system_open"
           target: "${WARP_PATH}"
         - type: "wait"
           duration: 1.0
         - type: "type_and_enter"
           text: "cd ${PROJECT_PATH}"
         - type: "wait"
           duration: 0.5
         - type: "type_and_enter"
           text: "npm run dev"
   ```
   *Salve o arquivo e clique em **Recarregar** na aba **Plugins**!*

## 🚀 Inicialização Automática (Autostart Invisível)

Quer que o Jarvis acorde junto com você? Clique com o botão direito no ícone dele na bandeja do Windows e ative **Iniciar com o Windows**. Ele fará tudo sozinho e iniciará oculto em segundo plano, consumindo pouquíssima memória.

## 🏛️ Arquitetura e Documentação

O Jarvis foi desenhado com arquitetura modular desacoplada em domínios de responsabilidade bem delimitados. Para entender seu funcionamento interno e subsistemas:

- 🧠 **[Visão Consolidada & Grafo de Funcionamento](./docs/architecture/jarvis_architecture_and_flow.md)**: Diagramas completos do ciclo de vida, máquina de estados finitos (`JarvisState`) e fluxo de ponta a ponta.
- 📚 **[Central de Documentação (docs/README.md)](./docs/README.md)**: Índice completo navegável com deep-dives de subsistemas (Roteamento de Comandos, UI PySide6, Cache SQLite) e diretrizes técnicas.

## 🗺️ Próximos Passos e Evolução

O Jarvis é um projeto vivo e em constante aprimoramento. 

No momento, o foco do desenvolvimento está em:
- **Polimento e Estabilidade:** Otimizações contínuas de latência, tolerância a ruídos no microfone e robustez da interface gráfica.
- **Novas Ferramentas e Integrações:** Expansão contínua do catálogo de ferramentas (`core/tools/`) e automações do Windows.
- **Distribuição e UX:** Refinamento do empacotamento portátil e simplificação de setup.

Acompanhe as novidades e releases em [Releases](https://github.com/Leturnos/python-jarvis/releases).

---
*Desenvolvido para facilitar a rotina de quem busca produtividade máxima.*
