import { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, type GestureResponderEvent, StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Chip, ErrorText, formatNumber } from '@/components/ui';
import { Colors, Spacing } from '@/constants/theme';
import { api, type Candle, type CandleInterval } from '@/lib/api';
import { useToken } from '@/lib/auth';

const c = Colors.dark;
const PRICE_H = 200;
const VOLUME_H = 48;
const RSI_H = 64;

const INTERVALS: { key: CandleInterval; label: string }[] = [
  { key: 'day', label: '일봉' },
  { key: 'week', label: '주봉' },
  { key: 'month', label: '월봉' },
];

type Overlay = 'ma' | 'bb' | 'volume' | 'rsi';
const OVERLAYS: { key: Overlay; label: string }[] = [
  { key: 'ma', label: '이동평균' },
  { key: 'bb', label: '볼린저밴드' },
  { key: 'volume', label: '거래량' },
  { key: 'rsi', label: 'RSI' },
];

const MA_LINES = [
  { key: 'ma5', label: '5', color: '#F5B544' },
  { key: 'ma20', label: '20', color: '#57C28D' },
  { key: 'ma60', label: '60', color: '#B48CFF' },
] as const;
const BB_COLOR = 'rgba(255, 200, 160, 0.55)';

type Point = { x: number; y: number } | null;

/** One straight piece of a line chart, drawn as a rotated thin View. */
function Segment({ a, b, color, width = 1.5 }: { a: { x: number; y: number }; b: { x: number; y: number }; color: string; width?: number }) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const length = Math.sqrt(dx * dx + dy * dy);
  return (
    <View
      style={{
        position: 'absolute',
        left: (a.x + b.x) / 2 - length / 2,
        top: (a.y + b.y) / 2 - width / 2,
        width: length,
        height: width,
        backgroundColor: color,
        transform: [{ rotate: `${Math.atan2(dy, dx)}rad` }],
      }}
    />
  );
}

function Line({ points, color }: { points: Point[]; color: string }) {
  const pieces = [];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    if (a && b) pieces.push(<Segment key={i} a={a} b={b} color={color} />);
  }
  return <>{pieces}</>;
}

/** Everything that does not move with the finger, so dragging stays smooth. */
const Plot = memo(function Plot({
  candles,
  width,
  overlays,
}: {
  candles: Candle[];
  width: number;
  overlays: Set<Overlay>;
}) {
  const step = width / candles.length;
  const bodyWidth = Math.max(1, step * 0.7);

  const values: number[] = [];
  for (const k of candles) {
    values.push(k.high, k.low);
    if (overlays.has('bb') && k.bb_upper !== null && k.bb_lower !== null) values.push(k.bb_upper, k.bb_lower);
    if (overlays.has('ma')) for (const m of MA_LINES) if (k[m.key] !== null) values.push(k[m.key] as number);
  }
  const max = Math.max(...values);
  const min = Math.min(...values);
  const range = max - min || 1;
  const y = (v: number) => 4 + (1 - (v - min) / range) * (PRICE_H - 8);
  const x = (i: number) => (i + 0.5) * step;
  const series = (pick: (k: Candle) => number | null): Point[] =>
    candles.map((k, i) => {
      const v = pick(k);
      return v === null ? null : { x: x(i), y: y(v) };
    });

  const maxVolume = Math.max(1, ...candles.map((k) => k.volume));
  const rsiY = (v: number) => 2 + (1 - v / 100) * (RSI_H - 4);

  return (
    <>
      <View style={{ height: PRICE_H }}>
        <ThemedText type="small" style={[styles.axis, { top: 0 }]}>
          {formatNumber(max)}
        </ThemedText>
        <ThemedText type="small" style={[styles.axis, { bottom: 0 }]}>
          {formatNumber(min)}
        </ThemedText>
        {overlays.has('bb') && (
          <>
            <Line points={series((k) => k.bb_upper)} color={BB_COLOR} />
            <Line points={series((k) => k.bb_lower)} color={BB_COLOR} />
          </>
        )}
        {candles.map((k, i) => {
          const up = k.close >= k.open;
          const color = up ? c.buy : c.sell;
          const top = y(Math.max(k.open, k.close));
          const bottom = y(Math.min(k.open, k.close));
          return (
            <View key={k.date}>
              <View style={[styles.wick, { left: x(i) - 0.5, top: y(k.high), height: Math.max(1, y(k.low) - y(k.high)), backgroundColor: color }]} />
              <View
                style={[
                  styles.body,
                  { left: x(i) - bodyWidth / 2, width: bodyWidth, top, height: Math.max(1, bottom - top), backgroundColor: color },
                ]}
              />
            </View>
          );
        })}
        {overlays.has('ma') &&
          MA_LINES.map((m) => <Line key={m.key} points={series((k) => k[m.key])} color={m.color} />)}
      </View>

      {overlays.has('volume') && (
        <View style={[styles.panel, { height: VOLUME_H }]}>
          {candles.map((k, i) => (
            <View
              key={k.date}
              style={{
                position: 'absolute',
                left: x(i) - bodyWidth / 2,
                width: bodyWidth,
                bottom: 0,
                height: Math.max(1, (k.volume / maxVolume) * VOLUME_H),
                backgroundColor: k.close >= k.open ? c.buy : c.sell,
                opacity: 0.5,
              }}
            />
          ))}
        </View>
      )}

      {overlays.has('rsi') && (
        <View style={[styles.panel, { height: RSI_H }]}>
          {[70, 30].map((level) => (
            <View key={level} style={[styles.guide, { top: rsiY(level) }]}>
              <ThemedText type="small" style={styles.guideLabel}>
                {level}
              </ThemedText>
            </View>
          ))}
          <Line points={candles.map((k, i) => (k.rsi === null ? null : { x: x(i), y: rsiY(k.rsi) }))} color={c.accent} />
        </View>
      )}
    </>
  );
});

function InfoRow({ candle, previous, overlays }: { candle: Candle; previous: Candle | null; overlays: Set<Overlay> }) {
  const change = previous ? ((candle.close - previous.close) / previous.close) * 100 : null;
  return (
    <View style={{ gap: 2 }}>
      <View style={styles.infoLine}>
        <ThemedText type="smallBold">{candle.date}</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          시 {formatNumber(candle.open)} 고 {formatNumber(candle.high)} 저 {formatNumber(candle.low)} 종{' '}
          {formatNumber(candle.close)}
        </ThemedText>
        {change !== null && (
          <ThemedText type="smallBold" style={{ color: change >= 0 ? c.buy : c.sell }}>
            {change >= 0 ? '+' : ''}
            {change.toFixed(2)}%
          </ThemedText>
        )}
      </View>
      <View style={styles.infoLine}>
        {overlays.has('ma') &&
          MA_LINES.map((m) => (
            <ThemedText key={m.key} type="small" style={{ color: m.color }}>
              {m.label} {candle[m.key] === null ? '-' : formatNumber(candle[m.key] as number)}
            </ThemedText>
          ))}
        {overlays.has('volume') && (
          <ThemedText type="small" themeColor="textMuted">
            거래량 {formatNumber(candle.volume)}
          </ThemedText>
        )}
        {overlays.has('rsi') && (
          <ThemedText type="small" style={{ color: c.accentText }}>
            RSI {candle.rsi === null ? '-' : candle.rsi.toFixed(1)}
          </ThemedText>
        )}
      </View>
    </View>
  );
}

/** Candle chart with day/week/month modes, indicator toggles and a touch crosshair. */
export function PriceChart({ symbol }: { symbol: string }) {
  const token = useToken();
  const [interval, setChartInterval] = useState<CandleInterval>('day');
  const [overlays, setOverlays] = useState<Set<Overlay>>(() => new Set<Overlay>(['ma', 'volume']));
  const [cache, setCache] = useState<Partial<Record<CandleInterval, Candle[]>>>({});
  const [error, setError] = useState<string | null>(null);
  const [width, setWidth] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);

  const candles = cache[interval];

  useEffect(() => {
    if (candles) return;
    let cancelled = false;
    api
      .candles(token, symbol, interval)
      .then((data) => {
        if (!cancelled) setCache((prev) => ({ ...prev, [interval]: data.candles }));
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [candles, interval, symbol, token]);

  const toggle = (key: Overlay) =>
    setOverlays((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const pick = useCallback(
    (e: GestureResponderEvent) => {
      if (!candles?.length || !width) return;
      const i = Math.floor((e.nativeEvent.locationX / width) * candles.length);
      setSelected(Math.min(candles.length - 1, Math.max(0, i)));
    },
    [candles, width],
  );

  const plot = useMemo(
    () => (candles && width ? <Plot candles={candles} width={width} overlays={overlays} /> : null),
    [candles, width, overlays],
  );

  const index = candles ? (selected ?? candles.length - 1) : 0;
  const current = candles?.[Math.min(index, candles.length - 1)];

  return (
    <View style={{ gap: Spacing.two }}>
      <View style={styles.chips}>
        {INTERVALS.map((it) => (
          <Chip
            key={it.key}
            label={it.label}
            selected={interval === it.key}
            onPress={() => {
              setChartInterval(it.key);
              setSelected(null);
              setError(null);
            }}
          />
        ))}
      </View>
      <View style={styles.chips}>
        {OVERLAYS.map((o) => (
          <Chip key={o.key} label={o.label} selected={overlays.has(o.key)} onPress={() => toggle(o.key)} />
        ))}
      </View>

      <ErrorText message={error} />
      {current && candles && (
        <InfoRow candle={current} previous={index > 0 ? candles[index - 1] : null} overlays={overlays} />
      )}

      <View
        onLayout={(e) => setWidth(e.nativeEvent.layout.width)}
        onStartShouldSetResponder={() => true}
        onMoveShouldSetResponder={() => true}
        onResponderTerminationRequest={() => true}
        onResponderGrant={pick}
        onResponderMove={pick}
        onResponderRelease={() => setSelected(null)}
        style={{ minHeight: PRICE_H }}>
        {!candles && !error && (
          <View style={[styles.loading, { height: PRICE_H }]}>
            <ActivityIndicator color={c.accent} />
          </View>
        )}
        {plot}
        {candles && selected !== null && width > 0 && (
          <View
            pointerEvents="none"
            style={[styles.crosshair, { left: ((selected + 0.5) * width) / candles.length }]}
          />
        )}
      </View>
      {candles && candles.length > 0 && (
        <ThemedText type="small" themeColor="textMuted">
          {candles[0].date} ~ {candles[candles.length - 1].date} · 차트를 누르고 움직이면 그날 값이 보여요
        </ThemedText>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
  wick: { position: 'absolute', width: 1 },
  body: { position: 'absolute', borderRadius: 1 },
  axis: { position: 'absolute', right: 0, fontSize: 11, lineHeight: 14, color: c.textMuted },
  panel: { marginTop: Spacing.two, borderTopWidth: 1, borderTopColor: c.border },
  guide: { position: 'absolute', left: 0, right: 0, height: 1, backgroundColor: c.border },
  guideLabel: { position: 'absolute', right: 0, top: -14, fontSize: 10, lineHeight: 12, color: c.textMuted },
  infoLine: { flexDirection: 'row', flexWrap: 'wrap', columnGap: Spacing.two, alignItems: 'baseline' },
  loading: { alignItems: 'center', justifyContent: 'center' },
  crosshair: { position: 'absolute', top: 0, bottom: 0, width: 1, backgroundColor: c.textSecondary, opacity: 0.6 },
});
