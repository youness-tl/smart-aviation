/** Illustration du héro de l'accueil : avion de ligne vu de dessus, au-dessus de la mer, nuages qui dérivent.
 *  Dessin original en SVG (aucune photo ni logo de compagnie) ; l'animation s'arrête si l'utilisateur réduit les
 *  mouvements (prefers-reduced-motion). */
export default function PlaneHero() {
  return (
    <div className="hero-art" aria-hidden="true">
      <div className="hero-sea" />
      <i className="cloud c1" />
      <i className="cloud c2" />
      <i className="cloud c3" />
      <i className="cloud c4" />
      <svg className="hero-plane" viewBox="0 0 400 420">
        <defs>
          <linearGradient id="fuselage" x1="0" x2="1">
            <stop offset="0" stopColor="#b9c5d3" />
            <stop offset="0.45" stopColor="#ffffff" />
            <stop offset="1" stopColor="#c3cedb" />
          </linearGradient>
          <linearGradient id="wing" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#f4f7fa" />
            <stop offset="1" stopColor="#cfd8e3" />
          </linearGradient>
          <linearGradient id="engine" x1="0" x2="1">
            <stop offset="0" stopColor="#8d9aab" />
            <stop offset="0.5" stopColor="#e9eef3" />
            <stop offset="1" stopColor="#8d9aab" />
          </linearGradient>
          <filter id="shadow-blur"><feGaussianBlur stdDeviation="7" /></filter>
        </defs>
        {/* ombre portée sur la mer, loin sous l'avion */}
        <g transform="translate(46 70) scale(0.9)" opacity="0.28" filter="url(#shadow-blur)">
          <Silhouette fill="#0b2a44" />
        </g>
        {/* ailes et stabilisateurs */}
        <path d="M184 150 L18 252 Q12 258 16 266 L22 270 L184 214 Z" fill="url(#wing)" stroke="#aab6c4" strokeWidth="1" />
        <path d="M216 150 L382 252 Q388 258 384 266 L378 270 L216 214 Z" fill="url(#wing)" stroke="#aab6c4" strokeWidth="1" />
        <path d="M18 252 L10 246 L14 262 Z" fill="var(--hero-accent)" />
        <path d="M382 252 L390 246 L386 262 Z" fill="var(--hero-accent)" />
        <path d="M188 332 L118 372 L118 384 L188 366 Z" fill="url(#wing)" stroke="#aab6c4" strokeWidth="1" />
        <path d="M212 332 L282 372 L282 384 L212 366 Z" fill="url(#wing)" stroke="#aab6c4" strokeWidth="1" />
        {/* réacteurs */}
        <rect x="100" y="170" width="22" height="56" rx="10" fill="url(#engine)" />
        <rect x="278" y="170" width="22" height="56" rx="10" fill="url(#engine)" />
        <rect x="103" y="166" width="16" height="8" rx="3" fill="#56657a" />
        <rect x="281" y="166" width="16" height="8" rx="3" fill="#56657a" />
        {/* fuselage */}
        <path d="M200 8 C214 8 221 40 221 74 L221 356 C221 384 211 402 200 410 C189 402 179 384 179 356 L179 74 C179 40 186 8 200 8 Z"
              fill="url(#fuselage)" stroke="#a7b3c2" strokeWidth="1" />
        {/* dérive (couleur de la marque) et cockpit */}
        <path d="M196 300 L200 412 L204 300 Z" fill="var(--hero-accent)" />
        <path d="M188 330 L200 318 L212 330 L212 346 L200 338 L188 346 Z" fill="var(--hero-accent)" opacity="0.85" />
        <path d="M189 42 Q200 33 211 42 L209 52 Q200 46 191 52 Z" fill="#1d2b3c" />
        <rect x="198" y="70" width="4" height="220" rx="2" fill="var(--hero-accent)" opacity="0.18" />
      </svg>
    </div>
  );
}

function Silhouette({ fill }: { fill: string }) {
  return (
    <g fill={fill}>
      <path d="M184 150 L18 252 L22 270 L184 214 Z" />
      <path d="M216 150 L382 252 L378 270 L216 214 Z" />
      <path d="M188 332 L118 372 L118 384 L188 366 Z" />
      <path d="M212 332 L282 372 L282 384 L212 366 Z" />
      <path d="M200 8 C214 8 221 40 221 74 L221 356 C221 384 211 402 200 410 C189 402 179 384 179 356 L179 74 C179 40 186 8 200 8 Z" />
    </g>
  );
}
