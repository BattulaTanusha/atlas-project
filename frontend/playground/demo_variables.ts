type Severity = "low" | "medium" | "high" | "critical";

type Ticket = {
  id: number;
  title: string;
  severity: Severity;
  cost: number;
};

export const tickets: Ticket[] = [
  { id: 1, title: "VPN drops", severity: "high", cost: 0.02 },
  { id: 2, title: "Printer offline", severity: "low", cost: 0.01 },
  { id: 3, title: "Site down", severity: "critical", cost: 0.05 },
  { id: 4, title: "Login failures", severity: "high", cost: 0.03 },
  { id: 5, title: "Billing error", severity: "medium", cost: 0.04 },
];

export const ticketTitles = tickets.map((ticket) => ticket.title);
export const criticalTickets = tickets.filter(
  (ticket) => ticket.severity === "critical",
);
export const totalCost = tickets.reduce(
  (sum, ticket) => sum + ticket.cost,
  0,
);

console.log("Ticket titles:", ticketTitles);
console.log("Critical tickets:", criticalTickets);
console.log("Total cost:", totalCost);
console.log("Original tickets:", tickets);