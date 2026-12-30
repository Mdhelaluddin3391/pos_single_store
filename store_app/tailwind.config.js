/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: "class",
  content: ["./App.{js,jsx,ts,tsx}", "./src/**/*.{js,jsx,ts,tsx}"],
  presets: [require("nativewind/preset")],
  theme: {
    extend: {
      colors: {
        'scanner-bg': '#121212',
        'scanner-card': '#1E1E1E',
        'scanner-accent': '#00E676',
        'scanner-danger': '#FF3D00',
      }
    },
  },
  plugins: [],
}
