import { useRef, type PointerEvent, type ReactNode } from 'react'
import { motion, useMotionValue, useReducedMotion, useSpring, useTransform } from 'motion/react'

const SPRING = { stiffness: 160, damping: 18, mass: 0.6 }

/**
 * Leans its contents toward the pointer in 3D, like a card held up to the light,
 * and springs flat again when the pointer leaves. Still under reduced motion.
 */
export default function Tilt({ children, max = 7, className }: { children: ReactNode; max?: number; className?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const still = useReducedMotion()
  const x = useMotionValue(0)
  const y = useMotionValue(0)
  const rotateX = useSpring(useTransform(y, [-0.5, 0.5], [max, -max]), SPRING)
  const rotateY = useSpring(useTransform(x, [-0.5, 0.5], [-max, max]), SPRING)

  const onMove = (e: PointerEvent) => {
    if (still || e.pointerType !== 'mouse') return
    const r = ref.current!.getBoundingClientRect()
    x.set((e.clientX - r.left) / r.width - 0.5)
    y.set((e.clientY - r.top) / r.height - 0.5)
  }
  const onLeave = () => {
    x.set(0)
    y.set(0)
  }

  return (
    <div ref={ref} className={className ? `tilt ${className}` : 'tilt'} onPointerMove={onMove} onPointerLeave={onLeave}>
      <motion.div className="tilt__card" style={{ rotateX, rotateY }}>
        {children}
      </motion.div>
    </div>
  )
}
