import Constants from 'expo-constants';

/**
 * Server address. Set EXPO_PUBLIC_API_URL (e.g. in mobile/.env) or
 * expo.extra.apiUrl in app.json. No trailing slash.
 */
export const API_URL: string = (
  process.env.EXPO_PUBLIC_API_URL ??
  (Constants.expoConfig?.extra?.apiUrl as string | undefined) ??
  'http://localhost:8000'
).replace(/\/$/, '');

/** EAS project id, needed for Expo push tokens (filled in by `eas init`). */
export const EAS_PROJECT_ID: string | undefined =
  (Constants.expoConfig?.extra?.eas?.projectId as string | undefined) ??
  Constants.easConfig?.projectId;
