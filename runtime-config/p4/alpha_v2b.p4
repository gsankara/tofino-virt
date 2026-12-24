/* p4-virt: alpha_v2b (v2_src applied before l2_fwd) = alpha + v2_src table; alpha + direct counter (pipe-0 continuity probe) */
/* -*- P4_16 -*- */
/* USER: alpha  -- standalone TNA program.
 * Role: pure L2 forwarder, keyed on ethernet.ether_type (ethernet only).
 * NOTE: deliberately uses GENERIC top-level names (ethernet_h, ig_headers_t,
 * Ingress, l2_fwd, IngressParser, ...) that COLLIDE with the other users'
 * programs -- this is what the consolidator must disambiguate by namespace.
 */
#include <core.p4>
#include <tna.p4>

header ethernet_h { bit<48> dst_addr; bit<48> src_addr; bit<16> ether_type; }
struct ig_headers_t  { ethernet_h ethernet; }
struct ig_metadata_t { bit<16> class_id; }
struct eg_headers_t  { }
struct eg_metadata_t { }

parser IngressParser(packet_in pkt, out ig_headers_t hdr, out ig_metadata_t meta,
        out ingress_intrinsic_metadata_t ig_intr_md) {
    state start {
        pkt.extract(ig_intr_md);
        pkt.advance(PORT_METADATA_SIZE);
        transition parse_ethernet;
    }
    state parse_ethernet { pkt.extract(hdr.ethernet); transition accept; }
}
control Ingress(inout ig_headers_t hdr, inout ig_metadata_t meta,
        in ingress_intrinsic_metadata_t ig_intr_md,
        in ingress_intrinsic_metadata_from_parser_t ig_prsr_md,
        inout ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md,
        inout ingress_intrinsic_metadata_for_tm_t ig_tm_md) {
    DirectCounter<bit<64>>(CounterType_t.PACKETS_AND_BYTES) l2_cnt;
    action send(PortId_t port) { ig_tm_md.ucast_egress_port = port; l2_cnt.count(); }
    action drop() { ig_dprsr_md.drop_ctl = 1; l2_cnt.count(); }
    table l2_fwd {
        key = { hdr.ethernet.ether_type : exact; }
        actions = { send; drop; }
        default_action = drop();
        size = 1024;
        counters = l2_cnt;
    }
    action mark_src(bit<48> m) { hdr.ethernet.src_addr = m; }
    table v2_src {
        key = { hdr.ethernet.dst_addr : ternary; }
        actions = { mark_src; NoAction; }
        default_action = NoAction();
        size = 256;
    }
    apply { v2_src.apply(); l2_fwd.apply(); }
}
control IngressDeparser(packet_out pkt, inout ig_headers_t hdr, in ig_metadata_t meta,
        in ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md) {
    apply { pkt.emit(hdr); }
}
parser EgressParser(packet_in pkt, out eg_headers_t hdr, out eg_metadata_t meta,
        out egress_intrinsic_metadata_t eg_intr_md) {
    state start { pkt.extract(eg_intr_md); transition accept; }
}
control Egress(inout eg_headers_t hdr, inout eg_metadata_t meta,
        in egress_intrinsic_metadata_t eg_intr_md,
        in egress_intrinsic_metadata_from_parser_t eg_prsr_md,
        inout egress_intrinsic_metadata_for_deparser_t eg_dprsr_md,
        inout egress_intrinsic_metadata_for_output_port_t eg_oport_md) {
    apply { }
}
control EgressDeparser(packet_out pkt, inout eg_headers_t hdr, in eg_metadata_t meta,
        in egress_intrinsic_metadata_for_deparser_t eg_dprsr_md) {
    apply { pkt.emit(hdr); }
}

Pipeline(IngressParser(), Ingress(), IngressDeparser(),
         EgressParser(),  Egress(),  EgressDeparser()) pipe;
Switch(pipe) main;
