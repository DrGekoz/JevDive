import { useRef } from 'react'
import { gsap } from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'
import { useGSAP } from '@gsap/react'
import { asset } from '../links'
import Wind from './Wind'
import { CAPTURES } from '../captures'

gsap.registerPlugin(ScrollTrigger, useGSAP)

const DIALOG = { w: CAPTURES.settings.width, h: CAPTURES.settings.height }
const KEY_FIELD = CAPTURES.settings.key
const SAVE = CAPTURES.settings.save
const ASK = CAPTURES['bar-ask']

const pct = (v: number, of: number) => `${((v / of) * 100).toFixed(2)}%`

type Props = {
  label?: string
  id?: string
  /** Draw its own sky and wind; off when the page already sets it on the sky. */
  sky?: boolean
}

/**
 * JevDive answering "Where do I paste my API key?" by pointing at its own
 * settings field: the bar arrives, the pointer glides in, the field is circled,
 * Save pulses, the caption appears. One GSAP timeline, started when the stage
 * scrolls into view; under reduced motion the end state shows and nothing moves.
 */
export default function Replay({ label = 'Paste it here', id, sky = true }: Props) {
  const stage = useRef<HTMLDivElement>(null)
  const timeline = useRef<gsap.core.Timeline | null>(null)

  useGSAP(
    () => {
      const media = gsap.matchMedia()
      media.add('(prefers-reduced-motion: no-preference)', () => {
        const ease = 'power3.out'
        gsap.set('.replay__ping', { autoAlpha: 0 })
        timeline.current = gsap
          .timeline({ paused: true, defaults: { ease, duration: 0.6 } })
          .fromTo('.replay__bar', { autoAlpha: 0, y: -12 }, { autoAlpha: 1, y: 0 }, 0.35)
          .fromTo(
            '.replay__pointer',
            { autoAlpha: 0, x: -90, y: -70 },
            { autoAlpha: 1, x: 0, y: 0, duration: 0.8, ease: 'power2.inOut' },
            1.0,
          )
          .fromTo('.replay__ring', { autoAlpha: 0, scale: 0.9 }, { autoAlpha: 1, scale: 1, ease: 'back.out(2)' }, 1.75)
          .set('.replay__ping', { autoAlpha: 1, scale: 0.35 }, 2.3)
          .to('.replay__ping', { autoAlpha: 0, scale: 1.2, duration: 0.9 }, 2.3)
          .fromTo('.replay__caption', { autoAlpha: 0, y: 10 }, { autoAlpha: 1, y: 0 }, 2.45)
        ScrollTrigger.create({
          trigger: stage.current,
          start: 'top 75%',
          once: true,
          onEnter: () => timeline.current?.play(),
        })
        return () => {
          timeline.current = null
        }
      })
      return () => media.revert() // kills the timeline and its ScrollTrigger
    },
    { scope: stage },
  )

  return (
    <figure className={sky ? 'replay' : 'replay replay--bare'} data-kind="product" id={id}>
      <div className="replay__stage" ref={stage}>
        {sky && (
          <>
            <div className="replay__sky" data-slot="desktop" data-alt="A bright blue sky with wind-blown clouds, as a desktop wallpaper">
              <img
                src={asset('photos/sky-wind.jpg')}
                width={2000}
                height={1330}
                alt=""
                style={{ objectPosition: '50% 40%' }}
                fetchPriority="high"
              />
            </div>
            <Wind />
          </>
        )}

        <img
          className="replay__bar"
          data-motion
          src={asset('captures/bar-ask.png')}
          width={ASK.width}
          height={ASK.height}
          alt="The JevDive bar with the question it heard: Where do I paste my API key?"
        />

        <div className="replay__dialog" style={{ aspectRatio: `${DIALOG.w} / ${DIALOG.h}` }}>
          <img
            src={asset('captures/settings.png')}
            width={DIALOG.w}
            height={DIALOG.h}
            alt="JevDive settings with OpenAI picked: API key, model and Fetch models"
          />
          <span
            className="replay__ring"
            data-motion
            aria-hidden="true"
            style={{
              left: pct(KEY_FIELD.x - 6, DIALOG.w),
              top: pct(KEY_FIELD.y - 7, DIALOG.h),
              width: pct(KEY_FIELD.w + 12, DIALOG.w),
              height: pct(KEY_FIELD.h + 14, DIALOG.h),
            }}
          />
          <span
            className="replay__pointer"
            data-motion
            aria-hidden="true"
            style={{ left: pct(KEY_FIELD.x + 120, DIALOG.w), top: pct(KEY_FIELD.y + 4, DIALOG.h) }}
          >
            <svg viewBox="0 0 24 30" width="24" height="30">
              <path d="M12 30 2 4h20z" />
            </svg>
            <span className="replay__tag">{label}</span>
          </span>
          <span
            className="replay__pulse"
            aria-hidden="true"
            style={{ left: pct(SAVE.x + SAVE.w / 2, DIALOG.w), top: pct(SAVE.y + SAVE.h / 2, DIALOG.h) }}
          >
            <span className="replay__ping" />
          </span>
        </div>

        <p className="replay__caption" data-motion>
          Paste your key here, then press Save.
        </p>
        <button type="button" className="replay__again" onClick={() => timeline.current?.restart()}>
          Play again
        </button>
      </div>
    </figure>
  )
}
