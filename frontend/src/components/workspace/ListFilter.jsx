import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui/select';

/** One filter of a `usePagedList`; `options` holds [value, label] pairs, "all" first. */
const ListFilter = ({ list, name, label, options }) => (
  <Select value={list.filters[name]} onValueChange={(value) => list.setFilter(name, value)}>
    <SelectTrigger aria-label={label}><SelectValue placeholder={label} /></SelectTrigger>
    <SelectContent>
      {options.map(([value, text]) => <SelectItem key={value} value={value}>{text}</SelectItem>)}
    </SelectContent>
  </Select>
);

export default ListFilter;
