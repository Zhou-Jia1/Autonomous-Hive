import { date } from "../api";
import type { Entity } from "../api";
import { Empty } from "./ui";

export function mergeEvents(previous: Entity[], incoming: Entity[]) {
  return Array.from(
    new Map(
      [...previous, ...incoming].map((event) => [event.id, event]),
    ).values(),
  )
    .sort((a, b) => Number(a.id) - Number(b.id))
    .slice(-200);
}

export function EventList({ events }: { events: Entity[] }) {
  if (!events.length) return <Empty>Events will appear as work progresses.</Empty>;
  return (
    <div className="event-list">
      {events.map((event) => (
        <div className="event" key={event.id}>
          <span className="event-dot" />
          <div>
            <strong>{event.type}</strong>
            <p>
              {event.payload?.summary ||
                event.payload?.error ||
                event.payload?.action ||
                event.payload?.message ||
                event.payload?.kind ||
                "Status updated"}
            </p>
            <small>{date(event.created_at)}</small>
          </div>
        </div>
      ))}
    </div>
  );
}
