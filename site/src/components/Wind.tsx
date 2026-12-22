import { useEffect, useRef } from 'react'

type Gust = { x: number; y: number; trail: [number, number][]; life: number; speed: number }

const TRAIL = 22

/**
 * Wind over the sky: thin streaks that ride a slow flow field from left to right.
 * Drawn on a canvas, paused off screen and when the tab is hidden; under reduced
 * motion it draws one still frame.
 */
export default function Wind({ count = 46 }: { count?: number }) {
  const ref = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = ref.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return

    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    let w = 0
    let h = 0
    let raf = 0
    let visible = false
    let t = 0

    const size = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      w = canvas.clientWidth
      h = canvas.clientHeight
      canvas.width = Math.round(w * dpr)
      canvas.height = Math.round(h * dpr)
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    }

    const spawn = (anywhere: boolean): Gust => ({
      x: anywhere ? Math.random() * w : -40 - Math.random() * w * 0.3,
      y: Math.random() * h,
      trail: [],
      life: 0,
      speed: 0.9 + Math.random() * 1.1,
    })

    // The wind's direction at a point: mostly rightwards, lifting and dipping in slow swells.
    const angle = (x: number, y: number) =>
      -0.12 + 0.38 * Math.sin(x * 0.0042 + t * 0.00022) * Math.cos(y * 0.0061 - t * 0.00017)

    size()
    let gusts = Array.from({ length: count }, () => spawn(true))

    const step = () => {
      t += 16
      for (const g of gusts) {
        const a = angle(g.x, g.y)
        g.x += Math.cos(a) * g.speed * 1.6
        g.y += Math.sin(a) * g.speed * 1.6
        g.trail.push([g.x, g.y])
        if (g.trail.length > TRAIL) g.trail.shift()
        g.life += 1
      }
      gusts = gusts.map((g) => (g.x > w + 40 || g.y < -40 || g.y > h + 40 ? spawn(false) : g))
    }

    const draw = () => {
      ctx.clearRect(0, 0, w, h)
      ctx.lineCap = 'round'
      for (const g of gusts) {
        const n = g.trail.length
        if (n < 2) continue
        const fadeIn = Math.min(g.life / 40, 1)
        for (let i = 1; i < n; i++) {
          const k = i / n
          ctx.strokeStyle = `rgba(255,255,255,${(0.55 * k * k * fadeIn).toFixed(3)})`
          ctx.lineWidth = 0.6 + 1.1 * k
          ctx.beginPath()
          ctx.moveTo(g.trail[i - 1][0], g.trail[i - 1][1])
          ctx.lineTo(g.trail[i][0], g.trail[i][1])
          ctx.stroke()
        }
      }
    }

    const loop = () => {
      step()
      draw()
      raf = visible && !document.hidden ? requestAnimationFrame(loop) : 0
    }

    const start = () => {
      if (!raf && visible && !document.hidden) raf = requestAnimationFrame(loop)
    }

    if (still) {
      for (let i = 0; i < TRAIL; i++) step()
      draw()
      return
    }

    const io = new IntersectionObserver(([e]) => {
      visible = e.isIntersecting
      start()
    })
    io.observe(canvas)
    const ro = new ResizeObserver(() => {
      size()
      gusts = gusts.map(() => spawn(true))
    })
    ro.observe(canvas)
    document.addEventListener('visibilitychange', start)

    return () => {
      cancelAnimationFrame(raf)
      io.disconnect()
      ro.disconnect()
      document.removeEventListener('visibilitychange', start)
    }
  }, [count])

  return <canvas ref={ref} className="wind" aria-hidden="true" />
}
