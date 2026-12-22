import { MotionConfig } from 'motion/react'
import BlurText from './components/reactbits/BlurText'
import Button from './components/Button'
import Modes from './components/Modes'
import Replay from './components/Replay'
import Tilt from './components/Tilt'
import { CAPTURES } from './captures'
import { asset, INSTALLER, RELEASE, REPO } from './links'
import { useScrollScenes } from './scroll'

function Nav() {
  return (
    <header className="nav">
      <div className="nav__inner">
        <a className="wordmark pill" href="#top" aria-label="JevDive home">
          <img src={asset('logo.png')} width={28} height={28} alt="" />
          JevDive
        </a>
        <div className="nav__group pill">
          <nav aria-label="Main">
            <ul className="nav__links">
              <li><a href="#stop">How it stops</a></li>
              <li><a href="#models">Models</a></li>
              <li><a href={REPO}>GitHub</a></li>
            </ul>
          </nav>
          <Button kind="primary" className="nav__cta" href={INSTALLER}>Download</Button>
        </div>
      </div>
    </header>
  )
}

function Hero() {
  return (
    <section className="hero" id="top">
      <div className="hero__frame">
        <div className="hero__sky" data-slot="hero-sky" data-alt="A bone-white mechanical keycap with a signal-orange dot on a dark desk">
          <img
            src={asset('photos/hero.jpg')}
            width={1248}
            height={832}
            alt=""
            style={{ objectPosition: '62% 50%' }}
            fetchPriority="high"
          />
        </div>
        <div className="container hero__inner">
          <div className="hero__text">
            <BlurText
              as="h1"
              className="hero__head"
              text="Computer use, on your say so."
              trigger="load"
              delay={60}
              stepDuration={0.5}
              animationFrom={{ filter: 'blur(8px)', opacity: 0.35, y: 8 }}
              animationTo={[{ filter: 'blur(0px)', opacity: 1, y: 0 }]}
              easing={[0.16, 1, 0.3, 1]}
            />
            <p className="lead">Say a task. JevDive sees your screen and does the clicking.</p>
            <div className="actions">
              <Button kind="primary" href={INSTALLER}>Download for Windows</Button>
              <Button kind="secondary" href={REPO}>Read the source</Button>
            </div>
            <p className="meta">Free and MIT licensed. Windows 10 and 11, 275&nbsp;MB.</p>
          </div>
          <div className="hero__stage">
            <Tilt max={5}>
              <Replay id="replay" sky={false} />
            </Tilt>
          </div>
        </div>
      </div>
    </section>
  )
}

const STOPS = [
  { keys: ['Esc', 'Esc'], line: 'Press Escape twice.' },
  { keys: ['Move the mouse'], line: 'Take the mouse back. It lets go.' },
  { keys: ['Ctrl', 'Alt', 'Space'], line: 'Press the shortcut that started it.' },
  { keys: ['Any corner'], line: 'Throw the pointer into a screen corner.' },
]

const MODELS = [
  { name: 'OpenAI', model: 'gpt-4.1', key: 'Key' },
  { name: 'Anthropic', model: 'claude-sonnet-5-5', key: 'Key' },
  { name: 'Google Gemini', model: 'gemini-2.5-flash', key: 'Free key' },
  { name: 'xAI', model: 'grok-4', key: 'Key' },
  { name: 'Groq', model: 'llama-4-scout', key: 'Key' },
  { name: 'Mistral', model: 'mistral-medium-latest', key: 'Key' },
  { name: 'Together', model: 'Qwen2.5-VL-72B', key: 'Key' },
  { name: 'OpenRouter', model: 'any vision model', key: 'Key' },
  { name: 'Ollama', model: 'qwen3-vl:8b-instruct', key: 'Nothing, runs locally' },
  { name: 'LM Studio', model: 'any local model', key: 'Nothing, runs locally' },
]

function ModesSection() {
  return (
    <section className="section" aria-labelledby="modes-h">
      <div className="container" data-rise>
        <Modes head={<h2 id="modes-h">Do it, or show me?</h2>} />
      </div>
    </section>
  )
}

function Stop() {
  return (
    <section className="section stop" id="stop" aria-labelledby="stop-h">
      <div className="container split">
        <div className="split__head" data-rise>
          <h2 id="stop-h">How do I stop it?</h2>
          <p className="lead">Any of these, any time.</p>
        </div>
        <ol className="split__body stop__list">
          {STOPS.map((s) => (
            <li key={s.line} className="stop__row" data-rise>
              <span className="stop__keys">
                {s.keys.map((k, i) => <kbd key={i}>{k}</kbd>)}
              </span>
              <span>{s.line}</span>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}

function Privacy() {
  return (
    <section className="band" aria-labelledby="privacy-h">
      <div className="band__photo" data-slot="desk" data-alt="A dark desk with a cream sheet of paper, a pen and a cup of coffee">
        <img src={asset('photos/desk.jpg')} width={1248} height={832} alt="" loading="lazy" style={{ objectPosition: '50% 50%' }} />
      </div>
      <div className="container band__inner">
        <div className="band__text" data-rise>
          <h2 id="privacy-h">Where do my screenshots go?</h2>
          <p className="lead">
            Only to the model you pick. No server, no account. Your key stays in Windows Credential
            Manager. With Ollama, nothing leaves your PC.
          </p>
        </div>
      </div>
    </section>
  )
}

function Models() {
  return (
    <section className="section" id="models" aria-labelledby="models-h">
      <div className="container split">
        <div className="split__head" data-rise>
          <h2 id="models-h">Which models can it use?</h2>
          <p className="lead">Any that reads images. Pick one in Settings.</p>
        </div>
        <div className="split__body models__scroll">
          <table className="models__table">
            <thead>
              <tr><th scope="col">Provider</th><th scope="col">Starts with</th><th scope="col">Needs</th></tr>
            </thead>
            <tbody>
              {MODELS.map((m) => (
                <tr key={m.name} data-rise>
                  <th scope="row">{m.name}</th>
                  <td><code>{m.model}</code></td>
                  <td>{m.key}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}

function Close() {
  return (
    <section className="section close" aria-labelledby="close-h">
      <div className="container close__inner">
        <div className="close__text" data-rise>
          <h2 id="close-h">Is it really free?</h2>
          <p className="lead">
            Yes. MIT licensed, no sign-up, no fee. You pay your model provider for what you use, or nothing
            with a local model.
          </p>
          <div className="actions">
            <Button kind="primary" href={INSTALLER}>Download for Windows</Button>
            <Button kind="secondary" href={RELEASE}>All releases</Button>
          </div>
        </div>
        <div className="close__side">
          <figure className="close__shot" data-kind="product" data-rise>
            <Tilt>
            <img src={asset('captures/bar-sorted.png')} width={CAPTURES['bar-sorted'].width} height={CAPTURES['bar-sorted'].height} alt="The JevDive bar reporting: Done. 214 files moved into Documents, Images, Installers and Archives." loading="lazy" />
            </Tilt>
          </figure>
          <div className="close__code" data-rise>
            <p className="meta">Or run it from source, with Python 3.10 or newer:</p>
            <pre><code>{`pip install git+${REPO}\njevdive run "open the Wi-Fi settings"`}</code></pre>
            <a className="link-btn" href={`${REPO}/blob/main/CONTRIBUTING.md`}>Read the contributing guide</a>
          </div>
        </div>
      </div>
    </section>
  )
}

function Footer() {
  return (
    <footer className="mast">
      <div className="container">
        <p className="mast__word" aria-hidden="true">JevDive</p>
        <div className="mast__row">
          <ul className="mast__links">
            <li><a href={REPO}>GitHub</a></li>
            <li><a href={RELEASE}>Releases</a></li>
            <li><a href={`${REPO}/blob/main/CONTRIBUTING.md`}>Contributing</a></li>
            <li><a href={`${REPO}/blob/main/SECURITY.md`}>Security</a></li>
            <li><a href={`${REPO}/blob/main/LICENSE`}>MIT License</a></li>
          </ul>
          <p className="meta">JevDive is an independent project, not affiliated with OpenAI.</p>
        </div>
      </div>
    </footer>
  )
}

export default function App() {
  useScrollScenes()
  return (
    <MotionConfig reducedMotion="user">
      <a className="skip" href="#main">Skip to content</a>
      <Nav />
      <main id="main">
        <Hero />
        <ModesSection />
        <Stop />
        <Privacy />
        <Models />
        <Close />
      </main>
      <Footer />
    </MotionConfig>
  )
}
