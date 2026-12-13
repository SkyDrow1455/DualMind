# DualMind

Asistente visual de escritorio para configuraciones con 2 monitores. Se inicia con pantalla de carga personalizada, se abre en tu segundo monitor, observa el monitor principal y responde en tiempo real usando Google Gemini con búsqueda web en vivo.

## Cómo iniciarlo

Haz doble clic en **`Iniciar_DualMind.bat`** (o ejecuta desde PowerShell):

```powershell
.venv\Scripts\python.exe main.py
```

Opciones útiles:
- `--no-splash`: omitir la pantalla de carga inicial.
- `--browser`: abrir en el navegador en lugar de la ventana nativa.

## Primer uso (1 minuto)

1. Haz clic en el botón **⚙ (Ajustes)** en la esquina superior derecha.
2. Pega tu **API Key de Google AI Studio** (`https://aistudio.google.com/apikey`).
3. Pulsa **Guardar clave y cargar modelos**: DualMind consultará automáticamente los modelos Gemini disponibles para tu cuenta y elegirá el Flash más rápido.
4. Elige arriba el **Monitor** que quieres observar (puedes pulsar el ícono de ojo 👁 para confirmar visualmente cuál es).

## Funciones incluidas

- **Pantalla de carga estilo launcher:** ventana sin bordes con el diseño de DualMind, progreso real de arranque y barra azul-esmeralda animada.
- **Modo Híbrido (`Manual` / `Auto`) con botón Iniciar/Detener monitoreo:** al cambiar a `Auto` espera tu clic en **▶ Iniciar monitoreo** antes de vigilar.
- **Espera inteligente al escribir o hacer scroll:** espera a que termines de escribir o moverte (3.5 s por defecto), detecta cambios locales por zonas, incluye revisión periódica de respaldo (10 s) y omite silenciosamente preguntas ya respondidas.
- **Respaldo automático multi-proveedor e indicador de cuota (v1.2.0):** si Gemini agota su cuota (`429`), DualMind rota primero a otro modelo Flash/Lite de Gemini y luego cambia automáticamente a proveedores gratuitos con visión (**Groq, OpenRouter, GitHub Models o Mistral**), mostrando el estado de cuota en vivo.
- **Gráficas interactivas y diagramas (v1.1.0):** funciones matemáticas con evaluador de precisión (curvas, derivadas, integrales sombreadas y puntos clave), gráficas de barras/líneas/pastel/dispersión con zoom y descarga PNG (**Plotly.js**), y diagramas de flujo o mapas conceptuales (**Mermaid.js**).
- **Búsqueda web en tiempo real (Google Search):** respuestas actualizadas con enlaces a fuentes.
- **Contexto de sesión + adjuntar/pegar imágenes (`Ctrl+V` o arrastrar y soltar).**
