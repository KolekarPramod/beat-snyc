/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ink: { 950: '#0b0d11', 900: '#111319', 850: '#151821', 800: '#1a1e28', 700: '#232835', 600: '#2e3443', 500: '#3c4456' },
        accent: { DEFAULT: '#7c5cff', soft: '#a58fff', dim: '#4b3aa3' },
        beat: '#f5b14c',
        cyanx: '#22d3ee',
      },
      fontFamily: { sans: ['Inter', 'system-ui', 'Segoe UI', 'Roboto', 'sans-serif'], mono: ['JetBrains Mono', 'ui-monospace', 'monospace'] },
    },
  },
  plugins: [],
}
