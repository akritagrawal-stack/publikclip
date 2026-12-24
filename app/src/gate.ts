// The gate window (gate.html): draws the screens of the publik module
// (src-tauri/src/publik.rs, through publik_gate.rs) and sends the button
// pressed back. It holds no state of its own: the Rust side says what to show.
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'

interface GateScreen {
  id: string
  title: string
  body: string
  note: string | null
  buttons: { id: string; label: string }[]
}

const titleEl = document.getElementById('title')!
const bodyEl = document.getElementById('body')!
const noteEl = document.getElementById('note')!
const buttonsEl = document.getElementById('buttons')!

// While publik is asked: how long it has been. A server that does not answer takes about 20 s.
let waiting: number | undefined

function connecting() {
  render({ id: 'connecting', title: 'publikclip', body: 'Connecting to publikhq.com…', note: null, buttons: [] })
}

function render(screen: GateScreen) {
  window.clearInterval(waiting)
  if (screen.id === 'connecting') {
    const since = Date.now()
    waiting = window.setInterval(() => {
      noteEl.textContent = `${Math.floor((Date.now() - since) / 1000)} s. When the server does not answer, this takes about 20 s.`
    }, 1000)
  }
  document.title = screen.title
  titleEl.textContent = screen.title
  bodyEl.textContent = screen.body
  noteEl.textContent = screen.note ?? ''
  buttonsEl.replaceChildren()
  screen.buttons.forEach((button, i) => {
    const el = document.createElement('button')
    el.type = 'button'
    el.textContent = button.label
    if (i > 0) el.className = 'secondary'
    el.addEventListener('click', () => {
      for (const b of buttonsEl.querySelectorAll('button')) b.disabled = true
      if (button.id === 'retry') connecting()
      invoke('publik_gate_press', { id: button.id }).catch(() => {
        for (const b of buttonsEl.querySelectorAll('button')) b.disabled = false
      })
    })
    buttonsEl.appendChild(el)
  })
}

connecting()
listen<GateScreen>('publik-gate-screen', (event) => render(event.payload)).catch(() => {})
invoke<GateScreen | null>('publik_gate_ready')
  .then((screen) => screen && render(screen))
  .catch(() => {})
