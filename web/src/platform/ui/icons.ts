// Explicit icon registry (keeps the bundle small; metadata refers to names).
import {
  Activity, AlertTriangle, Archive, ArrowLeftRight, ArrowRightLeft, Award, BadgeCheck, Banknote, BellRing, BookMarked, BookOpen, Bot, Boxes, Briefcase, Bug, Building, Building2,
  Calculator, Calendar, CalendarCheck, CalendarClock, CalendarDays, CalendarRange, Car, CarFront, ClipboardCheck, ClipboardList, Clock, Cog, Coins, CreditCard, Database, Factory,
  FileEdit, FileInput, FileSignature, FileSpreadsheet, FileText, Fingerprint, Flag, FolderKanban, Gift, GraduationCap, Hammer, HeartHandshake, IdCard, Landmark, Layers, LayoutTemplate,
  Library, LifeBuoy, LineChart, ListChecks, ListTodo, Megaphone, MessageSquareQuote, MessagesSquare, Microscope, MonitorSmartphone, NotebookPen, Package, PackageCheck, PackageMinus,
  PackageOpen, PackageSearch, PartyPopper, PhoneCall, PiggyBank, Plane, Plug, Presentation, Receipt, Repeat, RotateCcw, Route, Ruler, Scale, ScrollText, Send, Share2, ShieldAlert,
  ShieldCheck, ShoppingBag, ShoppingCart, Shuffle, Sparkles, Stamp, Star, Store, Swords, Target, Ticket, Timer, TimerReset, Truck, Undo2, UserMinus, UserPlus, UserRound, Users,
  UserSearch, Wallet, Warehouse, Workflow, Wrench, Network, Circle,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

const MAP: Record<string, LucideIcon> = {
  Activity, AlertTriangle, Archive, ArrowLeftRight, ArrowRightLeft, Award, BadgeCheck, Banknote, BellRing, BookMarked, BookOpen, Bot, Boxes, Briefcase, Bug, Building, Building2,
  Calculator, Calendar, CalendarCheck, CalendarClock, CalendarDays, CalendarRange, Car, CarFront, ClipboardCheck, ClipboardList, Clock, Cog, Coins, CreditCard, Database, Factory,
  FileEdit, FileInput, FileSignature, FileSpreadsheet, FileText, Fingerprint, Flag, FolderKanban, Gift, GraduationCap, Hammer, HeartHandshake, IdCard, Landmark, Layers, LayoutTemplate,
  Library, LifeBuoy, LineChart, ListChecks, ListTodo, Megaphone, MessageSquareQuote, MessagesSquare, Microscope, MonitorSmartphone, NotebookPen, Package, PackageCheck, PackageMinus,
  PackageOpen, PackageSearch, PartyPopper, PhoneCall, PiggyBank, Plane, Plug, Presentation, Receipt, Repeat, RotateCcw, Route, Ruler, Scale, ScrollText, Send, Share2, ShieldAlert,
  ShieldCheck, ShoppingBag, ShoppingCart, Shuffle, Sparkles, Stamp, Star, Store, Swords, Target, Ticket, Timer, TimerReset, Truck, Undo2, UserMinus, UserPlus, UserRound, Users,
  UserSearch, Wallet, Warehouse, Workflow, Wrench, Network,
};

export function iconFor(name?: string | null): LucideIcon {
  return (name && MAP[name]) || Circle;
}
