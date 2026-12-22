# JevDive website

The landing page at https://drgekoz.github.io/JevDive/, built with Vite, React and TypeScript
and prerendered to static HTML, so it reads without JavaScript.

```bash
npm install
npm run dev      # local server
npm run build    # type-check, build, prerender into dist/
```

`.github/workflows/pages.yml` deploys `dist/` to GitHub Pages on every push to `main` that touches `site/`.

- The app screenshots in `public/captures` come from the Electron app: `npm run capture` in `desktop/`
  renders the real bar and settings pages with scripted engine events and rewrites the images and
  `captures.json`, which records their sizes and where the settings fields sit.
- The sky photographs in `public/photos` are from Wikimedia Commons; their credits are in the page footer.
- Motion is split by kind. GSAP runs what scroll or a clock drives: the replay timeline
  (`Replay.tsx`) and the page's scroll scenes (`src/scroll.ts`: photo parallax, `data-rise` reveals,
  the footer word). Motion runs what React state drives: the Modes tabs and panels, and button
  hover and press. Under reduced motion, GSAP builds nothing and Motion skips transforms.
- The hero sky is a three.js scene (`src/components/Clouds.tsx`): about 1,900 billboard puffs shaded
  in a shader, drifting on the wind, with the camera steered by the pointer and sunk into the clouds
  by scroll. three.js loads after the page is up; under reduced motion or without WebGL it never
  starts and the photograph shows. Product shots lean toward the pointer in 3D (`Tilt.tsx`, Motion).
- `src/components/reactbits` holds an adapted React Bits component (BlurText).
