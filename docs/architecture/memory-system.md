# Sistema de memoria y recuperación

Estado: **implementado y testeado**. Validado con el modelo real en los escenarios del MVP (pendientes de hoy, recordar una preferencia y recuperarla en otra sesión, resumen de un proyecto).

## Regla base
```text
Obsidian (Markdown)       = memoria canónica, legible y editable por el usuario
.jarvis/index/vault.sqlite = derivado; `jarvis index --rebuild` lo reconstruye desde la Vault
```

## Estructura en la Vault (`vault.memory_dir`, por defecto `JARVIS/`)

```text
JARVIS/
  README.md                 qué es esta carpeta (type: system, excluida de la búsqueda)
  profile.md                perfil del usuario; lo desconocido es `unknown` (type: profile)
  memories/preferences|facts|episodes|procedures|temporary/AAAA-MM-DD-slug.md
  briefings/AAAA-MM-DD.md   briefing de la mañana (proactivo)
  reviews/AAAA-MM-DD.md     repaso nocturno con propuestas de memoria
```
JARVIS nunca reorganiza ni sobrescribe notas existentes, y no escribe fuera de `JARVIS/` salvo que el usuario lo pida (`create_note`, o `append_to_note` con confirmación).

## Niveles

| Nivel | Implementación |
|---|---|
| Working | `Session.messages`; ventana por turnos (12) **y** caracteres (14 000), cortada siempre en límites de turno |
| Episodic / Semantic / Procedural | notas en `memories/<kind>/` con frontmatter |
| Temporary | `kind: temporary` + `expires`; la búsqueda ignora las caducadas |

## Escribir memoria (`remember` → `MemoryStore.remember`)
- Se guarda si `importance ≥ memory.minimum_importance` (0.75) **o** si el usuario lo pidió explícitamente con sus palabras ("recuerda", "recuérdame", "anota", "no olvides"…). La señal de "explícito" sale del texto del usuario, nunca de un argumento que controle el modelo.
- **Protección contra envenenamiento**: si en el turno entró contenido no confiable (notas recuperadas o resultados de herramientas), solo se guarda con petición explícita del usuario.
- Detecta duplicados (texto normalizado), nunca sobrescribe y reindexa al instante.
- El repaso nocturno **propone** memorias a partir de la conversación del día; no las guarda solo.

Formato:
```yaml
---
type: memory
category: preference
kind: preference
importance: 0.85
confidence: 0.9
source: conversation
created: 2026-10-04
updated: 2026-10-04
expires: null
---
Prefiere las reuniones importantes por la tarde.
```

## Indexador (`retrieval/index.py`)
- Incremental: `mtime + size`, y luego `sha256` si cambiaron. Un archivo sin cambios cuesta un `stat()`. Elimina del índice lo borrado.
- Unidad = **sección** (por encabezado; las largas se trocean a ≤1500 caracteres). Los encabezados vacíos no ocupan resultados.
- Extrae frontmatter, título, tags (frontmatter e inline), wikilinks y tareas (`- [ ]`) con fecha del plugin Tasks (`📅 AAAA-MM-DD`) o de Dataview (`due:: …`).
- Excluye las carpetas de primer nivel de `vault.exclude`, los directorios ocultos y los archivos de más de 2 MB.

## Búsqueda (`retrieval/search.py`)
`score = cobertura × (bm25_norm + título + recencia + importancia) + frase_exacta`
- Plegado de acentos y plurales sencillos; palabras vacías en es/en. Prefijos solo para términos de ≥4 letras, para que "va" no coincida con "vault".
- Filtros por tag, carpeta y tipo; como máximo N secciones por nota. Cada resultado trae `reasons` (`jarvis search --explain`).
- **Sin búsqueda semántica todavía**: con lo léxico + metadata + cobertura cubrimos los escenarios medidos. Añadirla (embeddings locales) queda en el backlog, si aparecen fallos medibles.

## ContextEngine (`retrieval/context.py`)
Por turno, dentro de `retrieval.max_context_chars` (3000):
1. Hora en formato fijo (`lunes 2026-10-05 08:00 (UTC-04:00)`).
2. Campos conocidos del perfil.
3. Si la intención es de tareas o agenda: tareas agrupadas (ATRASADAS / HOY / PRÓXIMOS 7 DÍAS / SIN FECHA), con un **resumen de conteos fuera del bloque de datos**, más la agenda de hoy y mañana.
4. Secciones con `score ≥ 0.5` (hasta 4, y 3 por nota).

Todo va en `<untrusted_data>` dentro del mensaje del usuario. `jarvis debug retrieval "…"` muestra la consulta, los términos, los candidatos con sus puntuaciones y el contexto final.

## Pendiente
- Resumen comprimido de turnos antiguos (hoy se descartan por presupuesto).
- Búsqueda semántica opcional.
