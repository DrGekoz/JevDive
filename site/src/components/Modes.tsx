import { useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { motion, type Variants } from 'motion/react'
import { asset } from '../links'
import Tilt from './Tilt'
import { CAPTURES } from '../captures'

type Mode = {
  id: string
  tab: string
  line: string
  shots: { img: string; w: number; h: number; alt: string }[]
  mark?: { x: number; y: number; w: number; h: number }
}

const { 'bar-running': RUNNING, 'bar-done': DONE, 'bar-review': REVIEW, settings: SETTINGS } = CAPTURES

const MODES: Mode[] = [
  {
    id: 'do',
    tab: 'Do it',
    line: 'Ask for a result. JevDive clicks and types until it is done, and you watch every move.',
    shots: [
      { img: 'captures/bar-running.png', w: RUNNING.width, h: RUNNING.height, alt: 'The JevDive pill while it works: Opening Wi-Fi settings, with a Stop button.' },
      { img: 'captures/bar-done.png', w: DONE.width, h: DONE.height, alt: "The JevDive bar when finished: Done. Wi-Fi settings are open and you're connected to Home-5G." },
    ],
  },
  {
    id: 'show',
    tab: 'Show me',
    line: 'Ask how. It points, circles and captions on your screen, and leaves the clicking to you.',
    shots: [{ img: 'captures/settings.png', w: SETTINGS.width, h: SETTINGS.height, alt: 'The JevDive settings window, with the Fetch models button circled.' }],
    mark: SETTINGS.fetch,
  },
  {
    id: 'ask',
    tab: 'Ask me first',
    line: 'Sending, buying or deleting? It stops and waits for you to press Allow.',
    shots: [{ img: 'captures/bar-review.png', w: REVIEW.width, h: REVIEW.height, alt: 'The JevDive bar asking before it presses Send on an email to Alex, with Allow and Deny.' }],
  },
]

const pct = (v: number, of: number) => `${((v / of) * 100).toFixed(2)}%`

const SPRING = { type: 'spring', stiffness: 380, damping: 34 } as const
const EASE = [0.16, 1, 0.3, 1] as const

// A panel coming in: its line, then each capture in turn, then the circle on it.
const PANEL: Variants = { hidden: {}, shown: { transition: { staggerChildren: 0.09 } } }
const PART: Variants = {
  hidden: { opacity: 0, y: 14 },
  shown: { opacity: 1, y: 0, transition: { duration: 0.5, ease: EASE } },
}
const MARK: Variants = {
  hidden: { opacity: 0, scale: 0.88 },
  shown: { opacity: 1, scale: 1, transition: { ...SPRING, delay: 0.35 } },
}

export default function Modes({ head }: { head: ReactNode }) {
  const [active, setActive] = useState(0)
  const [switched, setSwitched] = useState(false) // the first panel is in the prerendered page: it shows without animating
  const tabs = useRef<(HTMLButtonElement | null)[]>([])
  const choose = (i: number) => {
    setActive(i)
    setSwitched(true)
  }

  const onKey = (e: KeyboardEvent) => {
    const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
    if (!step) return
    e.preventDefault()
    const next = (active + step + MODES.length) % MODES.length
    choose(next)
    tabs.current[next]?.focus()
  }

  return (
    <div className="split modes">
      <div className="split__head">
      {head}
      <div className="modes__tabs" role="tablist" aria-label="How JevDive helps" onKeyDown={onKey}>
        {MODES.map((m, i) => (
          <button
            key={m.id}
            ref={(el) => { tabs.current[i] = el }}
            className="modes__tab"
            role="tab"
            id={`tab-${m.id}`}
            aria-selected={i === active}
            aria-controls={`panel-${m.id}`}
            tabIndex={i === active ? 0 : -1}
            onClick={() => choose(i)}
          >
            {i === active && <motion.span className="modes__glow" layoutId="modes-glow" transition={SPRING} />}
            <span className="modes__label">{m.tab}</span>
          </button>
        ))}
      </div>
      </div>
      <div className="split__body">
      {MODES.map((m, i) => (
        <div
          key={m.id}
          className="modes__panel"
          role="tabpanel"
          id={`panel-${m.id}`}
          aria-labelledby={`tab-${m.id}`}
          hidden={i !== active}
        >
          {i === active && (
            <motion.div className="modes__content" variants={PANEL} initial={switched ? 'hidden' : false} animate="shown">
              <motion.p className="modes__line" variants={PART}>{m.line}</motion.p>
              <motion.figure className="modes__shot" data-kind="product" variants={PART}>
                <div className="modes__sky" data-slot="modes-sky" data-alt="A row of cream and orange ceramic shapes on a dark surface">
                  <img src={asset('photos/buttons.jpg')} width={1248} height={832} alt="" loading="lazy" />
                </div>
                {m.shots.map((shot) => (
                  <motion.div key={shot.img} className="modes__frame" style={{ maxWidth: Math.min(shot.w, 600) }} variants={PART}>
                    <Tilt>
                    <img src={asset(shot.img)} width={shot.w} height={shot.h} alt={shot.alt} loading="lazy" />
                    {m.mark && (
                      <motion.span
                        className="modes__mark"
                        aria-hidden="true"
                        variants={MARK}
                        style={{
                          left: pct(m.mark.x - 4, shot.w),
                          top: pct(m.mark.y - 4, shot.h),
                          width: pct(m.mark.w + 8, shot.w),
                          height: pct(m.mark.h + 8, shot.h),
                        }}
                      />
                    )}
                    </Tilt>
                  </motion.div>
                ))}
              </motion.figure>
            </motion.div>
          )}
        </div>
      ))}
      </div>
    </div>
  )
}
