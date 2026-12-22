import { useEffect, useRef } from 'react'
import { gsap } from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'

gsap.registerPlugin(ScrollTrigger)

const CLOUDS = 72
const DECK = 0.55 // the share of clouds in the low, wide deck; the rest are cumulus towers above it
const PUFFS = 26 // per cloud
const SPAN = 110 // clouds wrap around x = ±SPAN as the wind carries them
const WIND = 1.1 // world units a second
const SUN = [0.35, 0.8, 0.45] // where the light comes from, before normalising

const VERTEX = /* glsl */ `
  attribute vec3 offset;   // puff centre, relative to its cloud
  attribute vec4 cloud;    // cloud centre xyz, puff size
  attribute float seed;    // per puff noise seed
  uniform float uTime;
  varying vec2 vUv;
  varying float vSeed;
  varying float vHeight;   // 0 at the cloud's flat base, 1 at its top
  varying float vDepth;
  varying float vEdge;     // 1 in the middle of the field, 0 where clouds wrap

  void main() {
    float x = mod(cloud.x + uTime * ${WIND.toFixed(2)} + ${SPAN.toFixed(1)}, ${(SPAN * 2).toFixed(1)}) - ${SPAN.toFixed(1)};
    vec3 centre = vec3(x, cloud.y, cloud.z) + offset;
    vec4 view = modelViewMatrix * vec4(centre, 1.0);
    view.xy += position.xy * cloud.w;            // a billboard: always faces the camera
    gl_Position = projectionMatrix * view;
    vUv = uv;
    vSeed = seed;
    vHeight = clamp((offset.y + position.y * cloud.w * 0.6) / 9.0, 0.0, 1.0); // offset.y is the lift above the base
    vDepth = -view.z;
    vEdge = 1.0 - smoothstep(${(SPAN - 30).toFixed(1)}, ${SPAN.toFixed(1)}, abs(x));
  }
`

const FRAGMENT = /* glsl */ `
  uniform float uTime;
  uniform vec3 uSun;
  uniform vec3 uHaze;
  uniform float uFade;
  varying vec2 vUv;
  varying float vSeed;
  varying float vHeight;
  varying float vDepth;
  varying float vEdge;

  float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
  float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1, 0)), u.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), u.x), u.y);
  }
  float fbm(vec2 p) {
    float v = 0.0, a = 0.5;
    for (int i = 0; i < 4; i++) { v += a * noise(p); p *= 2.03; a *= 0.5; }
    return v;
  }

  void main() {
    vec2 p = vUv * 2.0 - 1.0;
    float r = length(p);
    float n = fbm(vUv * 3.2 + vSeed * 17.0 + uTime * 0.015);
    float shape = r + (n - 0.5) * 0.75;
    float alpha = smoothstep(1.0, 0.35, shape);
    if (alpha < 0.01) discard;

    // A puff is lit like a soft sphere: bright where it faces the sun, blue-grey beneath.
    vec3 normal = normalize(vec3(p * 0.9, sqrt(max(0.0, 1.0 - r * r)) + 0.25));
    float lit = clamp(dot(normal, uSun) * 0.6 + 0.4, 0.0, 1.0);
    float light = mix(lit, 1.0, 0.25) * mix(0.62, 1.0, vHeight);
    vec3 shadow = vec3(0.64, 0.71, 0.82);
    vec3 colour = mix(shadow, vec3(1.0), light) + (n - 0.5) * 0.06;

    float far = smoothstep(40.0, 190.0, vDepth);         // aerial perspective: distant clouds melt into the haze
    colour = mix(colour, uHaze, far * 0.85);
    alpha *= smoothstep(2.0, 12.0, vDepth);              // nothing pops right in front of the lens
    alpha *= vEdge * (1.0 - far * 0.35) * uFade;
    gl_FragColor = vec4(colour, alpha * 0.92);
  }
`

/** A seeded generator (mulberry32): every visit gets the same, checked composition. */
function seeded(seed: number) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/**
 * A sea of cumulus under the hero: about a thousand soft billboard puffs, shaded
 * like spheres lit from above, drifting on the wind. The camera steers a little
 * with the pointer and sinks into the clouds as the hero scrolls away. three.js
 * loads after the page is up; until then, without WebGL, or under reduced motion
 * the photograph beneath stays.
 */
export default function Clouds() {
  const ref = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = ref.current
    if (!canvas) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    let disposed = false
    let teardown = () => {}

    import('three').then((THREE) => {
      if (disposed) return
      let renderer: InstanceType<typeof THREE.WebGLRenderer>
      try {
        renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: false, powerPreference: 'high-performance' })
      } catch {
        return // no WebGL: the photograph stays
      }
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5))

      const scene = new THREE.Scene()
      const camera = new THREE.PerspectiveCamera(48, 1, 0.5, 260)

      const random = seeded(7)
      const spread = () => random() + random() + random() - 1.5 // gaussian-ish, about ±1.5
      const count = CLOUDS * PUFFS
      const offsets = new Float32Array(count * 3)
      const clouds = new Float32Array(count * 4)
      const seeds = new Float32Array(count)
      const order: { z: number; i: number }[] = []
      const raw: { o: number[]; c: number[]; s: number }[] = []
      for (let c = 0; c < CLOUDS; c++) {
        const deck = c < CLOUDS * DECK
        const z = -20 - random() * 200
        const cx = (random() * 2 - 1) * SPAN
        const cy = deck ? -21 + random() * 4 : -14 + random() * 6 + (z < -120 ? 3 : 0)
        const width = deck ? 18 + random() * 16 : 9 + random() * 14
        const tall = deck ? 2 + random() * 3 : 4 + random() * 6
        for (let p = 0; p < PUFFS; p++) {
          const dx = spread() * width * 0.55
          const lift = Math.abs(spread()) * tall * (1 - Math.min(Math.abs(dx) / width, 0.8)) // towers in the middle
          const dz = spread() * width * 0.35
          const size = 5 + random() * 6 * (1 - Math.abs(dx) / (width * 1.6))
          raw.push({ o: [dx, Math.max(lift, 0.5), dz], c: [cx, cy, z + dz, size], s: random() })
          order.push({ z: z + dz, i: raw.length - 1 })
        }
      }
      order.sort((a, b) => a.z - b.z) // far to near, so the transparent puffs blend in order
      order.forEach(({ i }, k) => {
        const r = raw[i]
        offsets.set([r.o[0], r.o[1], 0], k * 3)
        clouds.set(r.c, k * 4)
        seeds[k] = r.s
      })

      const quad = new THREE.PlaneGeometry(1, 1)
      const geometry = new THREE.InstancedBufferGeometry()
      geometry.index = quad.index
      geometry.setAttribute('position', quad.getAttribute('position'))
      geometry.setAttribute('uv', quad.getAttribute('uv'))
      geometry.setAttribute('offset', new THREE.InstancedBufferAttribute(offsets, 3))
      geometry.setAttribute('cloud', new THREE.InstancedBufferAttribute(clouds, 4))
      geometry.setAttribute('seed', new THREE.InstancedBufferAttribute(seeds, 1))
      geometry.instanceCount = count

      const uniforms = {
        uTime: { value: 0 },
        uSun: { value: new THREE.Vector3(...SUN).normalize() },
        uHaze: { value: new THREE.Color('#d9e7f4') },
        uFade: { value: 0 },
      }
      const material = new THREE.ShaderMaterial({
        vertexShader: VERTEX,
        fragmentShader: FRAGMENT,
        uniforms,
        transparent: true,
        depthWrite: false,
      })
      const mesh = new THREE.Mesh(geometry, material)
      mesh.frustumCulled = false // the billboards move in the shader; their bounds are not the quad's
      scene.add(mesh)

      // What scroll and the pointer steer; the loop eases the camera toward it.
      const rig = { y: 6, z: 0, pitch: -0.12 }
      const aim = { x: 0, y: 0 }
      const look = { x: 0, y: 0 }
      const sink = gsap.to(rig, {
        y: -4,
        z: -46,
        pitch: 0.02,
        ease: 'none',
        scrollTrigger: { trigger: canvas.closest('.hero') ?? canvas, start: 'top top', end: 'bottom top', scrub: 0.8 },
      })
      const onPointer = (e: PointerEvent) => {
        aim.x = (e.clientX / window.innerWidth) * 2 - 1
        aim.y = (e.clientY / window.innerHeight) * 2 - 1
      }
      window.addEventListener('pointermove', onPointer, { passive: true })

      const size = () => {
        const w = canvas.clientWidth
        const h = canvas.clientHeight
        if (!w || !h) return
        renderer.setSize(w, h, false)
        camera.aspect = w / h
        camera.updateProjectionMatrix()
      }
      size()
      const ro = new ResizeObserver(size)
      ro.observe(canvas)

      let raf = 0
      let visible = true
      let last = performance.now()
      let shown = false
      const frame = (now: number) => {
        const dt = Math.min((now - last) / 1000, 0.05)
        last = now
        uniforms.uTime.value += dt
        uniforms.uFade.value = Math.min(uniforms.uFade.value + dt * 0.8, 1)
        look.x += (aim.x - look.x) * Math.min(dt * 2.5, 1)
        look.y += (aim.y - look.y) * Math.min(dt * 2.5, 1)
        camera.position.set(look.x * 2.2, rig.y - look.y * 0.8, rig.z)
        camera.rotation.set(rig.pitch - look.y * 0.03, -look.x * 0.06, 0)
        renderer.render(scene, camera)
        if (!shown) {
          shown = true
          canvas.classList.add('is-on')
        }
        raf = visible && !document.hidden ? requestAnimationFrame(frame) : 0
      }
      const start = () => {
        if (!raf && visible && !document.hidden) {
          last = performance.now()
          raf = requestAnimationFrame(frame)
        }
      }
      const io = new IntersectionObserver(([e]) => {
        visible = e.isIntersecting
        start()
      })
      io.observe(canvas)
      document.addEventListener('visibilitychange', start)

      teardown = () => {
        cancelAnimationFrame(raf)
        io.disconnect()
        ro.disconnect()
        document.removeEventListener('visibilitychange', start)
        window.removeEventListener('pointermove', onPointer)
        sink.scrollTrigger?.kill()
        sink.kill()
        quad.dispose()
        geometry.dispose()
        material.dispose()
        renderer.dispose()
      }
    })

    return () => {
      disposed = true
      teardown()
    }
  }, [])

  return <canvas ref={ref} className="clouds" aria-hidden="true" data-keep />
}
