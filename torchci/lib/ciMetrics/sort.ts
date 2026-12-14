type SortWay = 1 | -1;

export interface SortBy {
  column: string;
  // 1: smallest first, or A to Z. -1: largest first, or Z to A.
  way: SortWay;
}

export interface SortColumn<Row> {
  key: string;
  sort?: (_row: Row) => number | string | null | undefined;
  // Text column: sorts A to Z first.
  text?: boolean;
}

// Next sort on header click (`asked` is active sort, `own` is table default).
export function nextSort<Row>(
  column: SortColumn<Row>,
  asked: SortBy | null,
  own: SortBy | null
): SortBy | null {
  const isOwn = own !== null && own.column === column.key;
  const first: SortWay = isOwn ? (-own.way as SortWay) : column.text ? 1 : -1;
  if (asked === null || asked.column !== column.key) {
    return { column: column.key, way: first };
  }
  // Default column toggles between own and flipped; other columns cycle
  // first -> flipped -> null (back to own).
  if (isOwn || asked.way !== first) return null;
  return { column: column.key, way: -first as SortWay };
}

export function sortRows<Row>(
  rows: Row[],
  columns: SortColumn<Row>[],
  asked: SortBy | null
): Row[] {
  const column = asked
    ? columns.find((each) => each.key === asked.column && each.sort)
    : undefined;
  if (!asked || !column || !column.sort) return rows;
  const value = column.sort;
  return [...rows].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    // Null/undefined values sort last in either direction.
    const noX = x === null || x === undefined;
    const noY = y === null || y === undefined;
    if (noX || noY) return noX === noY ? 0 : noX ? 1 : -1;
    if (typeof x === "string" || typeof y === "string") {
      return String(x).localeCompare(String(y)) * asked.way;
    }
    return (x - y) * asked.way;
  });
}
