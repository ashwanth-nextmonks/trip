import type { ReactNode } from 'react';
import { ActivityIndicator, Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';

export const colors = {
  bg: '#081522',
  card: '#14283b',
  text: '#ffffff',
  muted: '#a7b7c6',
  accent: '#87c9ff',
  warnBg: '#463b19',
  warnText: '#ffe6a0',
  danger: '#b32632',
  dangerText: '#ffb3b3',
  ok: '#1f6f43',
};

export function Screen({
  children,
  refreshing = false,
  onRefresh,
}: {
  children: ReactNode;
  refreshing?: boolean;
  onRefresh?: () => void;
}) {
  return (
    <ScrollView
      style={s.page}
      contentContainerStyle={s.content}
      keyboardShouldPersistTaps="handled"
      refreshControl={
        onRefresh ? (
          <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={colors.accent} colors={[colors.accent]} />
        ) : undefined
      }
    >
      {children}
    </ScrollView>
  );
}

export function Card({ children }: { children: ReactNode }) {
  return <View style={s.card}>{children}</View>;
}

export function Title({ children }: { children: ReactNode }) {
  return (
    <Text accessibilityRole="header" style={s.title}>
      {children}
    </Text>
  );
}

export function Heading({ children }: { children: ReactNode }) {
  return (
    <Text accessibilityRole="header" style={s.heading}>
      {children}
    </Text>
  );
}

export function Body({ children, muted, a11yLabel }: { children: ReactNode; muted?: boolean; a11yLabel?: string }) {
  return (
    <Text style={muted ? s.muted : s.body} accessibilityLabel={a11yLabel}>
      {children}
    </Text>
  );
}

export function Banner({ children, tone = 'warn' }: { children: ReactNode; tone?: 'warn' | 'danger' | 'info' }) {
  return (
    <View
      accessibilityRole="alert"
      style={[s.banner, tone === 'danger' && { backgroundColor: '#4a1a1f' }, tone === 'info' && { backgroundColor: '#17324a' }]}
    >
      <Text style={tone === 'danger' ? s.dangerText : s.warnText}>{children}</Text>
    </View>
  );
}

export function Button({
  label,
  onPress,
  disabled,
  tone = 'primary',
  hint,
  a11yLabel,
}: {
  label: string;
  onPress: () => void;
  disabled?: boolean;
  /** `light`: for buttons on a coloured notice, where the secondary fill would not stand out (accent fill, dark text). */
  tone?: 'primary' | 'secondary' | 'danger' | 'light';
  hint?: string;
  /** Screen-reader label when the visible label needs context (e.g. which trip it acts on). */
  a11yLabel?: string;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={a11yLabel ?? label}
      accessibilityHint={hint}
      accessibilityState={{ disabled: !!disabled }}
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => [
        s.button,
        tone === 'secondary' && s.buttonSecondary,
        tone === 'danger' && { backgroundColor: colors.danger },
        tone === 'light' && { backgroundColor: colors.accent },
        disabled && s.buttonDisabled,
        pressed && !disabled && { opacity: 0.8 },
      ]}
    >
      <Text style={[s.buttonText, tone === 'light' && { color: colors.bg }, disabled && { color: '#7d8b97' }]}>{label}</Text>
    </Pressable>
  );
}

export function Badge({ label, tone = 'info' }: { label: string; tone?: 'info' | 'warn' | 'ok' | 'danger' }) {
  const bg = { info: '#1e3a55', warn: colors.warnBg, ok: colors.ok, danger: '#5a1d24' }[tone];
  return (
    <View style={[s.badge, { backgroundColor: bg }]} accessible accessibilityLabel={`Status: ${label}`}>
      <Text style={s.badgeText}>{label}</Text>
    </View>
  );
}

export function Loading() {
  return <ActivityIndicator accessibilityLabel="Loading" color={colors.accent} style={{ marginVertical: 24 }} />;
}

export function ErrorText({ children }: { children: ReactNode }) {
  return (
    <Text accessibilityRole="alert" style={s.dangerText}>
      {children}
    </Text>
  );
}

export const s = StyleSheet.create({
  page: { flex: 1, backgroundColor: colors.bg },
  content: { padding: 20, paddingBottom: 60, gap: 12 },
  card: { backgroundColor: colors.card, padding: 16, borderRadius: 12, gap: 6 },
  title: { fontSize: 26, fontWeight: '700', color: colors.text },
  heading: { fontSize: 18, fontWeight: '700', color: colors.accent, marginTop: 4 },
  body: { color: colors.text, fontSize: 16, lineHeight: 23 },
  muted: { color: colors.muted, fontSize: 15, lineHeight: 21 },
  banner: { backgroundColor: colors.warnBg, padding: 14, borderRadius: 10 },
  warnText: { color: colors.warnText, fontSize: 15, lineHeight: 21 },
  dangerText: { color: colors.dangerText, fontSize: 15, lineHeight: 21 },
  button: { backgroundColor: '#2563a8', minHeight: 48, borderRadius: 10, justifyContent: 'center', paddingHorizontal: 16 },
  buttonSecondary: { backgroundColor: '#22384d' },
  buttonDisabled: { backgroundColor: '#1a2632' },
  buttonText: { color: '#fff', fontSize: 16, fontWeight: '600', textAlign: 'center' },
  badge: { alignSelf: 'flex-start', paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999 },
  badgeText: { color: '#fff', fontSize: 13, fontWeight: '600' },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap' },
  input: {
    backgroundColor: '#0e1e2e',
    color: '#fff',
    borderColor: '#2b4560',
    borderWidth: 1,
    borderRadius: 8,
    padding: 12,
    fontSize: 16,
    minHeight: 48,
  },
});
