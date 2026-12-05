# 🧠 Módulo Core - Diretrizes para Agentes

Este diretório contém a lógica de negócios essencial e as integrações para o assistente Jarvis, agora organizado por domínios de responsabilidade.

> 💡 **Arquitetura Consolidada:** Para visualizar os fluxos ponta a ponta e a máquina de estados global, consulte [`docs/architecture/jarvis_architecture_and_flow.md`](../docs/architecture/jarvis_architecture_and_flow.md).

## 📁 Detalhamento do Módulo

### 🏗️ Orquestração (Raiz de `core/`)
- **`controller.py`**: Orquestrador do loop de áudio que delega ativações ao `ActivationManager` e gerencia estados de ciclo de vida (`SLEEPING`, `SUSPENDED`).
- **`activation.py`**: Centraliza a lógica de decisão para ativação. Avalia o `ActivationContext` (scores de wake word, hotkeys e janelas em tela cheia). *Regra:* Não deve conter lógica de gravação, apenas decisão de estado.

### 🎙️ Áudio (`core/audio/`)
- **`audio_engine.py`**: Gerencia os streams do PyAudio e detecção de wake word offline. *Regra:* O processamento deve ser rápido e não bloqueante.
- **`audio_loop.py`**: Loop contínuo de leitura de áudio, detecção de fala, timeout de comando e reconexão de microfone.
- **`audio_cues.py`**: Feedback sonoro leve (bips de ativação/conclusão).
- **`portaudio_lock.py`**: Sincronização thread-safe (`PORTAUDIO_LOCK`) para inicialização e encerramento do PortAudio no Windows.
- **`stt_engine.py`**: Wrapper para o modelo `faster-whisper` com suporte a lazy loading e Silero VAD.
- **`tts_engine.py`**: Engine de Text-to-Speech (SAPI5 + Piper ONNX) com thread dedicada e fila de fala.
- **`voice_catalog.py` / `voice_dsp.py` / `voice_manager.py`**: Catálogo, download verificado por SHA-256 e efeitos DSP de vozes neurais.

### 🤖 Inteligência Artificial (`core/ai/` & `core/tools/`)
- **`llm_agent.py`**: Interface com o provedor de LLM. *Regra:* Prompts devem impor saída JSON estrita.
- **`command_resolver.py`**: Lógica de roteamento local (Match Exato e Fuzzy Match).
- **`prompt_guard.py`**: Camada de segurança contra injeção de prompt e sanitização de saída.
- **`conversation_memory.py`**: Memória conversacional multi-turn em janela deslizante para permitir perguntas de acompanhamento.
- **`sentence_buffer.py`**: Segmentação incremental de orações para streaming de resposta em TTS.
- **`tools/`**: Registro (`tool_registry.py`) e ferramentas nativas (`weather_tool.py`, `finance_tool.py`, `dev_port_tool.py`, `notes_tool.py`, `calendar_tool.py`, `clipboard_tool.py`, `timer_tool.py`, `calculator_tool.py`, `youtube_tool.py`, `web_search_tool.py`, `project_tool.py`, `git_tool.py`, `github_tool.py`).

### 🛡️ Segurança (`core/security/`)
- **`path_guard.py`**: Sandbox de caminhos (`PathGuard`) ancorada em `get_app_root()`, com bloqueio de travessia, symlinks externos, dispositivos reservados DOS e NTFS ADS.

### 🧠 Abstração e Cache de LLM (`core/llm/` & `core/cache/`)
- **`llm/base.py`**: Definição de `BaseLLMProvider`.
- **`llm/litellm_provider.py`**: Integração multi-provedor (Gemini, OpenAI, Anthropic, DeepSeek, OpenRouter) via LiteLLM.
- **`cache/sqlite_cache.py`**: Implementação de cache SQLite das respostas do LLM indexadas por hash SHA-256 das instruções e contexto.

### 🎵 Mídia e Integrações (`core/media/`)
- **`resolver.py`**: Resolução dinâmica de comandos de mídia para provedores como Spotify ou controle do SO.
- **`nlp.py`**: Extração local de intenções de mídia usando palavras-chave (play, pause, skip, volume, etc.).
- **`cv_matcher.py`**: Casamento de templates OpenCV multi-escala genérico.
- **`spotify_automator.py`**: Automação física do Spotify (visão computacional + ativação de janela).
- **`providers/spotify.py`**: Automação do Spotify baseada em busca visual por templates e controle de janela.
- **`providers/os_controller.py`**: Controle de mídia nativo do Windows (teclas de mídia virtuais).

### ⚙️ Execução e Automação (`core/execution/`)
- **`dispatcher.py`**: Roteia comandos e valida `risk_level` antes da execução.
- **`execution_plan.py`**: Define o esquema estruturado de passos para automação.
- **`worker.py`**: Thread worker que processa a fila de tarefas de forma assíncrona.
- **`step_executor.py`**: Roteia e executa cada passo (`ExecutionStep`) do plano de automação.
- **`window_manager.py`**: Interação física genérica com o Windows (janelas, digitação, estabilização de janelas).
- **`plan_builder.py`**: Traduz configurações e targets em planos de execução (`ExecutionPlan`).
- **`job_queue.py`**: Gerenciamento e histórico de tarefas da sessão.

### 🔌 Extensibilidade (`core/plugins/`)
- **`plugin_manager.py`**: Carregador dinâmico de arquivos YAML de automação.
- **`macro_manager.py`**: Criação inteligente de macros (plugins) a partir do histórico via LLM.

### 🕒 Runtime e Estado (`core/runtime/`)
- **`state.py`**: Single Source of Truth para o estado lógico (`JarvisState`).
- **`monitor.py`**: Monitoramento de memória e coleta de lixo (GC) automática.
- **`rate_limiter.py`**: Controle de quotas e limites de uso da API de LLM.

### 🛠️ Infraestrutura e Dados (`core/infra/` & `core/persistence/`)
- **`infra/config.py`**: Carregador centralizado de configuração (YAML + ENV) com escrita atômica e lock.
- **`infra/first_run.py`**: Controle e detecção de primeira execução.
- **`infra/keyring_manager.py`**: Acesso seguro a segredos via OS Keyring.
- **`infra/logger_config.py`**: Configuração global de logs.
- **`infra/network.py`**: Opener HTTPS-only com validação pré-hop de redirecionamentos e `certifi`.
- **`infra/presets.py`**: Perfis de desempenho (`ultra_economic`, `economic`, `balanced`, `performance`, `auto`).
- **`infra/updater.py` / `infra/update_preferences.py`**: Verificação, download verificado (SHA-256) e aplicação segura de atualizações via GitHub Releases.
- **`persistence/history_db.py`**: Gerencia o SQLite `data/history.db` para auditoria.

### 💻 Interface de Usuário (`core/ui/`)
- **`app_controller.py`**: Controlador central da UI baseado em PySide6 e integração do ciclo de vida da aplicação (inclusive `QSystemTrayIcon` e modo Onboarding).
- **`main_window.py`**: Janela principal com suporte a navegação por abas (`Pivot`).
- **`tabs/`**: Abas modulares do painel:
  - `status_tab.py`: Painel principal de status, microfone, calibração e diagnóstico.
  - `history_tab.py`: Tabela de auditoria do histórico de execuções com busca e atualização.
  - `plugins_tab.py`: Visualização e recarregamento de plugins padrão e do usuário.
  - `settings_tab.py`: Painel de preferências, seleção de provedor LLM, gerenciamento de chaves via Keyring, vozes, atualizações e autostart.
- **`command_palette_qt.py`**: Interface de entrada rápida via teclado (Spotlight-like) registrada via hotkey global.
- **`security_ui.py`**: Diálogo modal PySide6 para autorização de comandos com nível de risco elevado.
- **`notifications.py` / `desktop_notifications.py`**: Notificações nativas do Windows e HUD flutuante no desktop.
- **`voice_overlay.py` / `screen_position.py`**: HUD visual flutuante com feedback de escuta do microfone em tempo real.
- **`widgets/`**: Widgets personalizados (`status_card.py`, `title_bar.py`, `audio_calibration_dialog.py`, `hotkey_recorder.py`, `safe_slider.py`, `voice_combo_box.py`).

### 🧱 Utilitários Compartilhados (`core/shared/`)
- **`paths.py`**: Resolução portável de diretórios (`get_app_root`, `get_user_data_dir`, `get_user_config_path`, `get_log_dir`, `get_user_plugins_dir`) compatível com modo desenvolvimento, portátil (`portable.flag`) e `%APPDATA%` (`sys.frozen`). Não deve importar logger nem infraestrutura.
- **`sqlite_base.py`**: Base SQLite com WAL e `busy_timeout`.
- **`utils.py`**: Funções auxiliares (ex: `normalize_text`, `manage_autostart`, `trim_working_set`).
- **`voice_responses.py`**: Frases e avaliação segura de confirmação por voz.
- **`constants.py` / `errors.py`**: Constantes globais e definições de exceções (Technical vs Business).

## ⚠️ Considerações Importantes
- **Especificidades do Windows:** Muitos módulos dependem fortemente de `win32gui`, `win32con` e `pythoncom`.
- **Tratamento de Erros:** A degradação suave é fundamental. Falhas em IA não devem travar o sistema.
- **Segurança:** O `risk_level` deve ser validado sempre no `dispatcher` antes da execução física.
- **UI Desacoplada:** *Regra:* Mantenha lógica de negócios e orquestração fora das classes de UI (Widgets/Window). Toda comunicação entre a UI e o Core deve ser feita através do `AppController` ou do `JarvisTrayAdapter`.
- **Caminhos Portáveis:** *Regra:* Nunca use caminhos absolutos nem assuma `cwd`. Use `get_app_root()` de `core.shared.paths` para localizar recursos em tempo de execução.
