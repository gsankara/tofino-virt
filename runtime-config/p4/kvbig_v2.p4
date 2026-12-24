/* p4-virt: kvbig v2 = beta + v2_mark table (simulated upgrade) */
/* -*- P4_16 -*- */
/* USER: beta  -- standalone TNA program.
 * Role: IPv4 forwarder with TTL decrement, keyed on ipv4.dst_addr.
 * Parses ethernet + ipv4 (a DIFFERENT header set / parser graph than alpha).
 * Reuses the same generic identifiers on purpose (collision test).
 */
#include <core.p4>
#include <tna.p4>

const bit<16> ETHERTYPE_IPV4 = 0x0800;

header ethernet_h { bit<48> dst_addr; bit<48> src_addr; bit<16> ether_type; }
header ipv4_h {
    bit<4> version; bit<4> ihl; bit<8> diffserv; bit<16> total_len;
    bit<16> identification; bit<3> flags; bit<13> frag_offset;
    bit<8> ttl; bit<8> protocol; bit<16> hdr_checksum;
    bit<32> src_addr; bit<32> dst_addr;
}
struct ig_headers_t  { ethernet_h ethernet; ipv4_h ipv4; }
struct ig_metadata_t { bit<32> nexthop; }
struct eg_headers_t  { }
struct eg_metadata_t { }

parser IngressParser(packet_in pkt, out ig_headers_t hdr, out ig_metadata_t meta,
        out ingress_intrinsic_metadata_t ig_intr_md) {
    state start {
        pkt.extract(ig_intr_md);
        pkt.advance(PORT_METADATA_SIZE);
        transition parse_ethernet;
    }
    state parse_ethernet {
        pkt.extract(hdr.ethernet);
        transition select(hdr.ethernet.ether_type) {
            ETHERTYPE_IPV4: parse_ipv4;
            default: accept;
        }
    }
    state parse_ipv4 { pkt.extract(hdr.ipv4); transition accept; }
}
control Ingress(inout ig_headers_t hdr, inout ig_metadata_t meta,
        in ingress_intrinsic_metadata_t ig_intr_md,
        in ingress_intrinsic_metadata_from_parser_t ig_prsr_md,
        inout ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md,
        inout ingress_intrinsic_metadata_for_tm_t ig_tm_md) {
    action fwd(PortId_t port) {
        hdr.ipv4.ttl = hdr.ipv4.ttl - 1;
        ig_tm_md.ucast_egress_port = port;
    }
    action drop() { ig_dprsr_md.drop_ctl = 1; }
    table ipv4_fwd {
        key = { hdr.ipv4.dst_addr : exact; }
        actions = { fwd; drop; }
        default_action = drop();
        size = 65536;
    }
    action set_dscp(bit<6> d) { hdr.ipv4.diffserv[7:2] = d; }
    table v2_mark {
        key = { hdr.ipv4.src_addr : ternary; }
        actions = { set_dscp; NoAction; }
        default_action = NoAction();
        size = 512;
    }
    apply {
        if (hdr.ipv4.isValid()) { v2_mark.apply(); ipv4_fwd.apply(); }
    }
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
