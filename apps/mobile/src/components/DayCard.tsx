import { Text, View } from 'react-native';

import type { Booking, Day } from '../api/types';
import { timeLabel, weekdayOf } from '../lib/format';
import { Badge, Body, Card, s } from './ui';

export function DayCard({ day, bookings }: { day: Day; bookings: Booking[] }) {
  const fixed = bookings.filter((b) => day.booking_ids.includes(b.id));
  const weekday = weekdayOf(day.date);
  return (
    <Card>
      <Text accessibilityRole="header" style={s.heading}>
        Day {day.day_index} · {weekday}, {day.date}
      </Text>
      {!!day.source_weekday_label && day.source_weekday_label !== weekday && (
        <Text style={s.dangerText}>
          Date check: your import says {day.source_weekday_label}; the calendar says {weekday}.
        </Text>
      )}
      {fixed.map((b) => (
        <View
          key={b.id}
          accessible
          accessibilityLabel={`Fixed time, cannot be changed by edits: ${b.label}, ${timeLabel(b)}`}
          style={{ borderLeftWidth: 3, borderLeftColor: '#ffcf5c', paddingLeft: 10, gap: 2 }}
        >
          <Body>🔒 {b.label}</Body>
          <Body muted>{timeLabel(b)}</Body>
          <Body muted>Fixed time (user-declared) · reservation not verified</Body>
        </View>
      ))}
      {day.stops.map((stop, i) => (
        <View key={stop.stop_key} style={{ gap: 2 }}>
          {i > 0 && <Body muted>↓ Travel time: Unknown (no routing provider)</Body>}
          <Body>
            {stop.place_name}
            {stop.added_by === 'mock_ai' ? ' (AI suggestion)' : ''}
          </Body>
          <View style={s.row}>
            <Badge label={stop.place_status === 'verified' ? 'Verified place' : 'Unverified place'} tone={stop.place_status === 'verified' ? 'ok' : 'warn'} />
            <Badge label={stop.place_id ? 'Linked to catalog' : 'Not linked to a catalog place'} tone={stop.place_id ? 'info' : 'warn'} />
          </View>
          {!!stop.planned_local_time && <Body muted>{timeLabel(stop)}</Body>}
          {!!stop.note && <Body muted>Note: {stop.note}</Body>}
        </View>
      ))}
      {day.stops.length === 0 && <Body muted>No stops planned.</Body>}
      <Body muted>
        Overnight: {day.overnight.label ? `${day.overnight.label} (user-provided, not verified)` : 'Not specified'}
      </Body>
      {!!day.note && <Body muted>Day note: {day.note}</Body>}
    </Card>
  );
}
