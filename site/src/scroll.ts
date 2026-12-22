import { gsap } from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'
import { SplitText } from 'gsap/SplitText'
import { useGSAP } from '@gsap/react'

gsap.registerPlugin(ScrollTrigger, SplitText, useGSAP)

/** Parallax on a photo: it is drawn larger than its frame and drifts as the frame scrolls past. */
function drift(photo: string, frame: string, from: number, to: number, start = 'top bottom') {
  gsap.fromTo(
    photo,
    { yPercent: from, scale: 1.16 },
    { yPercent: to, ease: 'none', scrollTrigger: { trigger: frame, start, end: 'bottom top', scrub: true } },
  )
}

/**
 * The page's scroll-driven motion, all GSAP: the hero and privacy photos drift,
 * anything marked data-rise rises in as it reaches the viewport, and the footer
 * word comes up letter by letter. Nothing runs under reduced motion.
 */
export function useScrollScenes() {
  useGSAP(() => {
    const media = gsap.matchMedia()
    media.add('(prefers-reduced-motion: no-preference)', () => {
      drift('.hero__sky img', '.hero', 0, 8, 'top top')
      drift('.band__photo img', '.band', -8, 8)

      gsap.set('[data-rise]', { autoAlpha: 0, y: 28 })
      ScrollTrigger.batch('[data-rise]', {
        start: 'top 88%',
        once: true,
        onEnter: (batch) =>
          gsap.to(batch, { autoAlpha: 1, y: 0, duration: 0.8, ease: 'power3.out', stagger: 0.08, overwrite: true }),
      })

      SplitText.create('.mast__word', {
        type: 'chars',
        mask: 'chars',
        autoSplit: true, // splits again once the display font has loaded
        onSplit: (self) =>
          gsap.from(self.chars, {
            yPercent: 110,
            stagger: 0.04,
            ease: 'power2.out',
            scrollTrigger: { trigger: '.mast', start: 'top bottom', end: 'bottom bottom', scrub: 0.6 },
          }),
      })
    })
    return () => media.revert()
  })
}
