import { motion } from 'motion/react'
import type { ReactNode } from 'react'

const SPRING = { type: 'spring', stiffness: 500, damping: 28 } as const

/** A link styled as a button that lifts on hover and gives under the finger. */
export default function Button({ href, kind, className, children }: {
  href: string
  kind: 'primary' | 'secondary'
  className?: string
  children: ReactNode
}) {
  return (
    <motion.a
      className={`btn btn--${kind}${className ? ` ${className}` : ''}`}
      href={href}
      whileHover={{ y: -2 }}
      whileTap={{ y: 1, scale: 0.97 }}
      transition={SPRING}
    >
      {children}
    </motion.a>
  )
}
