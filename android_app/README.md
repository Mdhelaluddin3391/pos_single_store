# ExiDash POS — Pure Native Android App (Expo / React Native)

Pure React Native Android client (**zero WebView / Capacitor**) matching `store_app_mobile` tech stack (`Expo 57`, `React 19`, `RN 0.86`).

## Target Plans (POS SaaS)
- `OFFLINE_POS` — Single-location Retail Store (POS)
- `OFFLINE_MULTI` — Multi-location Retail HQ + Mega Hub + Branches

## Google Play Billing Product IDs
- `exidash_offline_pos_monthly` / `exidash_offline_pos_yearly`
- `exidash_offline_multi_monthly` / `exidash_offline_multi_yearly`

## Next Build Commands
```bash
cd exidash_pos_saas/android_app
npm install
npx eas build --platform android --profile production
```
