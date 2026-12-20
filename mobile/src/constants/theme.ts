/**
 * App colors. Same warm-orange dark palette as the web dashboard
 * (backend/app/static/status.html). The app is dark only, so light and dark
 * point at the same palette.
 */

import '@/global.css';

import { Platform } from 'react-native';

const Palette = {
  // surfaces
  background: '#1A1410', // canvas
  backgroundRecessed: '#120D0A',
  backgroundElement: '#241B15', // cards
  backgroundSelected: '#31241B', // fields, pressed rows
  border: 'rgba(255, 200, 160, 0.14)',
  borderStrong: 'rgba(255, 170, 100, 0.40)',
  // text
  text: '#FFF3E8',
  textSecondary: '#E6CDB8',
  textMuted: '#B8998A',
  // accent
  accent: '#FF8A3D',
  accentText: '#FFAB70',
  accentSoft: 'rgba(255, 138, 61, 0.16)',
  onAccent: '#1A1410',
  // states
  ok: '#57C28D',
  warn: '#F5B544',
  bad: '#FF7187',
  idle: '#8C7466',
  // Korean market convention: buy/up = red, sell/down = blue
  buy: '#FF7187',
  buySoft: 'rgba(223, 58, 69, 0.16)',
  sell: '#61B0FF',
  sellSoft: 'rgba(52, 133, 250, 0.16)',
} as const;

export const Colors = { light: Palette, dark: Palette } as const;

export type ThemeColor = keyof typeof Colors.light & keyof typeof Colors.dark;

export const Fonts = Platform.select({
  ios: {
    /** iOS `UIFontDescriptorSystemDesignDefault` */
    sans: 'system-ui',
    /** iOS `UIFontDescriptorSystemDesignSerif` */
    serif: 'ui-serif',
    /** iOS `UIFontDescriptorSystemDesignRounded` */
    rounded: 'ui-rounded',
    /** iOS `UIFontDescriptorSystemDesignMonospaced` */
    mono: 'ui-monospace',
  },
  default: {
    sans: 'normal',
    serif: 'serif',
    rounded: 'normal',
    mono: 'monospace',
  },
  web: {
    sans: 'var(--font-display)',
    serif: 'var(--font-serif)',
    rounded: 'var(--font-rounded)',
    mono: 'var(--font-mono)',
  },
});

export const Spacing = {
  half: 2,
  one: 4,
  two: 8,
  three: 16,
  four: 24,
  five: 32,
  six: 64,
} as const;

export const BottomTabInset = Platform.select({ ios: 50, android: 80 }) ?? 0;
export const MaxContentWidth = 800;

/** Corner radii, matching the web dashboard. */
export const Radius = {
  small: 8,
  field: 14,
  card: 20,
} as const;
