/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: "class",
  content: ["./App.{js,jsx,ts,tsx}", "./src/**/*.{js,jsx,ts,tsx}"],
  presets: [require("nativewind/preset")],
  theme: {
    extend: {
      colors: {
        'scanner-bg': '#0F172A',
        'scanner-card': '#1E293B',
        'scanner-accent': '#4ADE80',
        'scanner-danger': '#EF4444',
      }
    },
  },
  plugins: [],
}
