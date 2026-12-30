/* Field help shared by the editor, change review and guided tasks. */
"use strict";

const HDMI_VRR_OFF = "Turning HDMI VRR off also clears CinemaVRR (24p movie cadence switching), Negative M VRR (downward frame-rate smoothing), and Quick Media Switching (QMS / seamless refresh switching). M Delta and Fast VActive (FVA) stay unchanged.";

window.TOOLTIPS = {
    "manufacturer_id": {
        label: "Manufacturer ID",
        description: "Three uppercase letters identify the manufacturer. Some drivers and color profiles use this code together with the model number.",
    },
    "model_code": {
        label: "Model code",
        description: "A number from 0 to 65535 identifies a model within the manufacturer’s product line. Changing it may affect monitor-specific settings.",
    },
    "serial": {
        label: "Serial number",
        description: "A 32-bit number identifies an individual display. Zero means the numeric serial number is unspecified.",
    },
    "monitor_name": {
        label: "Monitor name",
        description: "A printable ASCII name of up to 13 characters in the base block. Applications may display this name when choosing a monitor.",
    },
    "screen_width_cm": {
        label: "Image width",
        description: "Visible width in centimeters, up to 255. In EDID 1.4, a single zero dimension makes the other byte an aspect ratio code. Two zero dimensions leave size unspecified.",
    },
    "screen_height_cm": {
        label: "Image height",
        description: "Visible height in centimeters, up to 255. In EDID 1.4, a single zero dimension makes the other byte an aspect ratio code. Two zero dimensions leave size unspecified.",
    },
    "gamma": {
        label: "Gamma",
        description: "Enter 1.00 to 3.54 in hundredths. Clearing the base gamma in EDID 1.4 requires transfer data in an extension.",
    },
    "dpms_standby": {
        label: "Standby",
        description: "Indicates support for the standby power state.",
    },
    "dpms_suspend": {
        label: "Suspend",
        description: "Indicates support for the suspend power state.",
    },
    "dpms_active_off": {
        label: "Active off",
        description: "Indicates support for the active-off power state.",
    },
    "input_depth_limit": {
        label: "Input depth limit",
        description: "Choose the highest advertised input depth in bits per component. Check each color format in the review.",
    },
    "digital_bit_depth": {
        label: "Digital color depth",
        description: "EDID 1.4 uses code 0 for undefined depth and codes 1 through 6 for 6, 8, 10, 12, 14 or 16 bits per color channel. Code 7 is reserved.",
    },
    "min_v_rate_hz": {
        label: "Minimum vertical rate",
        description: "Lowest vertical scan rate in hertz. The range descriptor is distinct from the HDMI variable refresh window.",
    },
    "max_v_rate_hz": {
        label: "Maximum vertical rate",
        description: "Highest vertical scan rate in hertz. EDID 1.4 can encode rates up to 510 Hz using the range offsets. Earlier versions allow up to 255 Hz.",
    },
    "min_h_rate_khz": {
        label: "Minimum horizontal rate",
        description: "Lowest supported line frequency in kilohertz. A value of 30 means 30,000 lines per second.",
    },
    "max_h_rate_khz": {
        label: "Maximum horizontal rate",
        description: "Highest supported line frequency in kilohertz. EDID 1.4 supports values up to 510 kHz with range offsets. Earlier versions allow up to 255 kHz.",
    },
    "max_pixel_clock_mhz": {
        label: "Maximum pixel clock",
        description: "Upper pixel clock in MHz. The standard descriptor uses 10 MHz steps. A CVT range descriptor can also encode a correction in steps of 0.25 MHz.",
    },
    "timings": {
        label: "Established timings",
        description: "Each bit advertises a predefined legacy resolution and refresh rate. Clearing it removes that declaration only.",
    },
    "h_active": {
        label: "Horizontal active",
        description: "Visible pixels in each line. Standard timings encode 256 to 2288 pixels in steps of 8. Detailed timings use their own limits.",
    },
    "v_active": {
        label: "Vertical active",
        description: "Visible lines in the encoded timing. Interlaced detailed timings store lines per field. A full frame combines two fields.",
    },
    "dtd_h_active": {
        label: "Horizontal active",
        description: "Visible pixels per line in this detailed timing (up to 4,095 in EDID DTD blocks or 65,536 in DisplayID blocks).",
    },
    "dtd_v_active": {
        label: "Vertical active",
        description: "Visible full-frame lines in this detailed timing (up to 4,095 per field in EDID DTD blocks or 65,536 in DisplayID blocks). Interlaced timings require an even full-frame line count.",
    },
    "aspect_ratio": {
        label: "Aspect ratio",
        description: "The standard timing derives its height from width and aspect ratio. Code 0 means 1:1 before EDID 1.3 and 16:10 from EDID 1.3 onward.",
    },
    "refresh_rate": {
        label: "Standard timing rate",
        description: "Choose 60 to 123 Hz in whole hertz. Other rates require a different timing format.",
    },
    "new_frl_rate": {
        label: "Fixed Rate Link",
        description: "This is the advertised limit across all lanes. The active link can run at a lower rate. EDID cannot report lane lock or the negotiated rate. Codes 1 and 2 use three lanes. Codes 3 through 9 use four. HDMI 2.2 codes 7, 8 and 9 mean 64, 80 and 96 Gbit/s. Zero disables FRL.",
    },
    "min_hz": {
        label: "DisplayID minimum refresh rate",
        description: "The encoded minimum in Hz. DisplayID 2.x dynamic video and Adaptive-Sync can encode zero. A positive Adaptive-Sync minimum lets the editor calculate the lower limit for each matching RB3 timing.",
    },
    "max_hz": {
        label: "DisplayID maximum refresh rate",
        description: "The upper rate in Hz. DisplayID dynamic video uses the absolute value, including zero. For a new or changed Adaptive-Sync range, the maximum must match the nominal rate of a listed CVT-RB3 timing. A lower base timing limits operation to its own nominal rate.",
    },
    "vrr_goal_min": {
        label: "Minimum variable refresh rate",
        description: "Enter a positive whole number below the maximum. To turn VRR off, choose Disable variable refresh.",
        impact: "Raising the minimum above 24 Hz also clears HDMI CinemaVRR (24p movie cadence switching) if enabled.",
    },
    "vrr_goal_max": {
        label: "Maximum variable refresh rate",
        description: "Enter a positive whole number above the minimum and within every advertised range.",
    },
    "vrr_min": {
        label: "Minimum VRR",
        description: "Choose 1 to 48 Hz. Set both rates to 0 to disable HDMI VRR.",
        impact: HDMI_VRR_OFF,
    },
    "vrr_max": {
        label: "Maximum VRR",
        description: "Choose a maximum of 100 to 1023 Hz. With a positive minimum, 0 follows the active video mode. Set both rates to 0 to disable HDMI VRR.",
        impact: HDMI_VRR_OFF,
    },
    "enabled": {
        label: "Capability flag",
        description: "Indicates support for this feature. Enable it only when the connected equipment supports it.",
    },
    "max_tmds_char_rate": {
        label: "Maximum TMDS character rate",
        description: "The HDMI Forum record accepts 345 to 600 MHz in 5 MHz steps. Zero leaves this field unspecified. Lower limits belong in the legacy HDMI record.",
    },
    "dsc_max_slices": {
        label: "Maximum DSC slices",
        description: "This is a selector for a slice count and decoding rate. Choose one of the listed combinations supported by the display. The selector value differs from the physical count.",
    },
    "monitor_serial": {
        label: "Text serial number",
        description: "A printable ASCII serial string of up to 13 characters in the base block. Separate from the numeric serial number.",
    },
    "dsc_max_chunk": {
        label: "DSC chunk capacity",
        description: "Maximum compressed video data allowed per line, from 1 to 64 KiB. Entering 0 resets an existing limit to 1 KiB with DSC enabled and leaves an unset limit empty.",
    },
    "dsc_frl_rate": {
        label: "Maximum FRL with DSC",
        description: "The highest link rate while decoding compressed video. Choose a code from 0 through 9 that does not exceed the main FRL code or the display’s original DSC limit.",
    },
    "dc_30bit": {
        label: "30-bit deep color",
        description: "Indicates support for HDMI deep color with 10 bits per channel.",
    },
    "dc_36bit": {
        label: "36-bit deep color",
        description: "Indicates support for HDMI deep color with 12 bits per channel.",
    },
    "dc_48bit": {
        label: "48-bit deep color",
        description: "Indicates support for HDMI deep color with 16 bits per channel.",
    },
    "dc_y444": {
        label: "Deep color for YCbCr 4:4:4",
        description: "Extends the supported deep-color modes to YCbCr 4:4:4 signals.",
    },
    "clock_mhz": {
        label: "Maximum TMDS clock",
        description: "The legacy HDMI record accepts up to 340 MHz in 5 MHz steps. A value of zero leaves the clock unspecified.",
    },
    "graphics": {
        label: "Graphics content",
        description: "Indicates that the display recognizes the HDMI graphics content type.",
    },
    "photo": {
        label: "Photo content",
        description: "Indicates that the display recognizes the HDMI photo content type.",
    },
    "cinema": {
        label: "Cinema content",
        description: "Indicates that the display recognizes the HDMI cinema content type.",
    },
    "game": {
        label: "Game content",
        description: "Indicates that the display recognizes the HDMI game content type. Automatic low latency is a separate feature.",
    },
    "video_ms": {
        label: "Video latency",
        description: "Reported video delay in milliseconds for progressive signals, or all signals without separate interlaced values. Use even values from 0 to 500.",
    },
    "audio_ms": {
        label: "Audio latency",
        description: "Reported audio delay in milliseconds for progressive signals, or all signals without separate interlaced values. Use even values from 0 to 500.",
    },
    "interlaced_video_ms": {
        label: "Interlaced video latency",
        description: "Video processing delay specifically for interlaced input, from 0 to 500 ms in 2 ms steps.",
    },
    "interlaced_audio_ms": {
        label: "Interlaced audio latency",
        description: "Audio processing delay specifically for interlaced input, from 0 to 500 ms in 2 ms steps.",
    },
    "allm": {
        label: "Auto Low Latency Mode",
        description: "Indicates that a source can ask the display to switch to low-latency processing.",
    },
    "fapa": {
        label: "FAPA start location",
        description: "Indicates whether the display can accept a packet area during the blanking interval immediately after the first active video line.",
    },
    "dsc_1p2": {
        label: "Display Stream Compression",
        description: "Indicates support for decoding DSC 1.2 over HDMI. The compressed link rate, slice count and line capacity also constrain available modes.",
    },
    "scdc": {
        label: "Status and Control Data Channel",
        description: "Indicates support for the HDMI control channel used for functions such as scrambling and link status.",
    },
    "eotf_sdr": {
        label: "Traditional SDR",
        description: "Supports the traditional standard dynamic range transfer characteristic.",
    },
    "eotf_hdr": {
        label: "Traditional HDR",
        description: "Supports the traditional high dynamic range response. PQ and HLG have separate flags.",
    },
    "eotf_pq": {
        label: "Perceptual Quantizer",
        description: "Supports the SMPTE ST 2084 transfer characteristic used with PQ-based HDR content.",
    },
    "eotf_hlg": {
        label: "Hybrid Log-Gamma",
        description: "Supports the HLG transfer characteristic used in some HDR broadcasts.",
    },
    "hdr_metadata_type1": {
        label: "Static metadata type 1",
        description: "Indicates that the display accepts static mastering and content light level metadata.",
    },
    "hdr_max_lum": {
        label: "Desired peak luminance",
        description: "Peak content light level in cd/m². Enter 50 to approximately 12,526. The EDID stores a logarithmic code, so the decoded result may differ slightly.",
    },
    "hdr_max_avg_lum": {
        label: "Desired frame-average luminance",
        description: "Highest desired frame-average content light level in cd/m². You can specify this independently of peak luminance.",
    },
    "hdr_min_lum": {
        label: "Desired minimum luminance",
        description: "A positive black level in cd/m² up to 1% of peak. The minimum is encoded relative to peak. Frame-average luminance is optional.",
    },
    "bt2020_rgb": {
        label: "BT.2020 RGB",
        description: "Indicates support for RGB signals with BT.2020 colorimetry. Physical color gamut depends on the display.",
    },
    "bt2020_ycc": {
        label: "BT.2020 YCbCr",
        description: "Indicates support for YCbCr signals with BT.2020 colorimetry.",
    },
    "dci_p3": {
        label: "P3 with D65 and DCI white points",
        description: "This flag declares support for both P3D65 and P3DCI signals as defined by SMPTE ST 2113.",
    },
    "fl_fr": {
        label: "Front left and right",
        description: "The first pair of front speaker positions.",
    },
    "lfe": {
        label: "Low-frequency effects",
        description: "A dedicated low-frequency effects channel.",
    },
    "fc": {
        label: "Front center",
        description: "The front center speaker, often used for dialogue.",
    },
    "dc_420_30bit": {
        label: "4:2:0 30-bit deep color",
        description: "Indicates support for 10-bit YCbCr 4:2:0 video over HDMI.",
    },
    "dc_420_36bit": {
        label: "4:2:0 36-bit deep color",
        description: "Indicates support for 12-bit YCbCr 4:2:0 video over HDMI.",
    },
    "dc_420_48bit": {
        label: "4:2:0 48-bit deep color",
        description: "Indicates support for 16-bit YCbCr 4:2:0 video over HDMI.",
    },
    "fva": {
        label: "Fast VActive",
        description: "Indicates support for sending active video lines faster than the refresh interval to reduce frame latency.",
    },
    "m_delta": {
        label: "M delta",
        description: "Indicates that the display expects variable refresh timing changes to stay within a limited step per frame.",
    },
    "negative_mvrr": {
        label: "Negative M VRR",
        description: "Indicates support for downward frame-rate smoothing during HDMI variable refresh.",
    },
    "qms_tfr_min": {
        label: "QMS minimum frame rate",
        description: "Indicates whether Quick Media Switching supports slowing to the minimum variable refresh rate.",
    },
    "qms_tfr_max": {
        label: "QMS maximum frame rate",
        description: "Indicates whether Quick Media Switching supports raising to the maximum variable refresh rate.",
    },
    "dsc_native_420": {
        label: "DSC native 4:2:0",
        description: "Indicates support for native YCbCr 4:2:0 encoding with Display Stream Compression.",
    },
    "dsc_all_bpp": {
        label: "DSC all bit rates",
        description: "Indicates support for all DSC compressed bits-per-pixel rates rather than only whole-number rates.",
    },
    "dsc_10bpc": {
        label: "DSC 10-bit color",
        description: "Indicates support for 10 bits per color channel with Display Stream Compression.",
    },
    "dsc_12bpc": {
        label: "DSC 12-bit color",
        description: "Indicates support for 12 bits per color channel with Display Stream Compression.",
    },
    "dsc_16bpc": {
        label: "DSC 16-bit color",
        description: "Indicates support for 16 bits per color channel with Display Stream Compression.",
    },
    "ictcp": {
        label: "ICtCp colorimetry",
        description: "Indicates support for ICtCp color encoding, typically paired with PQ or HLG HDR signals.",
    },
    "min_vblank_us": {
        label: "Requested vertical blanking",
        description: "Minimum vertical blanking duration in microseconds when calculating a reduced-blanking timing.",
    },
    "early_vsync": {
        label: "Early vertical sync",
        description: "Places the vertical sync pulse earlier within vertical blanking when using CVT-RB3 timing.",
    },
    "video_optimized": {
        label: "Fractional video rate (1000/1001)",
        description: "Scales the timing clock slightly so standard rates match 23.976, 59.94, or 119.88 Hz video.",
    },
    "gamma_unspecified": {
        label: "Omit base gamma",
        description: "Leaves the base gamma value unspecified in EDID 1.4 when transfer data is provided in an extension.",
    },
    "preferred_timing_native": {
        label: "First timing is native",
        description: "Marks the first detailed timing as the panel’s native pixel format and refresh rate.",
    },
    "native_color_depth": {
        label: "Native panel color depth",
        description: "Advertises the physical bit depth per color channel of the display panel.",
    },
    "bl_br": {
        label: "Rear or side surround speakers",
        description: "Marks a pair of speakers behind or beside the listener. Older displays treat this setting as back left and right, while newer decoders read it as side surround left and right.",
    },
    "bc": {
        label: "Back center",
        description: "A single center speaker behind the listener.",
    },
    "flc_frc": {
        label: "Front left and right of center",
        description: "Front speaker positions on either side of the center speaker.",
    },
    "rlc_rrc": {
        label: "Back left and right speakers",
        description: "Marks the back left and right speaker pair. Older audio layouts treated this as an alternate name for the rear pair, while newer decoders separate it from side surrounds.",
    },
    "ce_overunderscan": {
        label: "Consumer video scan",
        description: "Choose how consumer video formats (CE) are displayed. Zero means these formats are unsupported. Overscan crops the image edges.",
    },
    "it_overunderscan": {
        label: "Computer video scan",
        description: "Choose how computer video formats (IT) are displayed. Zero means these formats are unsupported. Overscan can hide desktop edges.",
    },
    "pt_overunderscan": {
        label: "Preferred timing scan",
        description: "Zero uses the CE or IT setting for the preferred timing. A nonzero choice overrides that setting for the preferred timing only.",
    },
    "qs": {
        label: "Selectable RGB range",
        description: "Advertises support for full and limited RGB. CTA-861-I requires this on new displays. This setting cannot set or verify the active output range.",
    },
    "qy": {
        label: "Selectable YCbCr range",
        description: "Advertises support for full and limited YCbCr. CTA-861-I ties this bit to YCbCr support on new displays. This setting cannot set or verify the active output range.",
    },
    "vic": {
        label: "Video identification code",
        description: "A CTA code for a defined timing. Choose VIC 1 through 127 or 193 through 219. For instance, VIC 16 identifies 1920 × 1080 progressive video at 60 Hz.",
    },
    "native": {
        label: "Native video format",
        description: "Marks a format as native. The CTA short descriptor can carry this flag only for VICs 1 through 64.",
    },
    "format_code": {
        label: "Audio format",
        description: "The codec in this short audio descriptor. Choose LPCM for uncompressed audio or a supported compressed format. Code 15 requires an additional format code.",
    },
    "channels": {
        label: "Maximum audio channels",
        description: "The number of supported channels for the selected format. Use 2 for stereo, 6 for 5.1 or 8 for 7.1 where supported.",
    },
    "sample_rates_khz": {
        label: "Audio sample rates",
        description: "Choose the supported rates from 32, 44.1, 48, 88.2, 96, 176.4 and 192 kHz. Some codecs support only a subset.",
    },
    "max_bitrate_kbps": {
        label: "Maximum audio bitrate",
        description: "Peak compressed bitrate in kbit/s, in steps of 8 up to 2040. Only applicable codecs use this field.",
    },
    "bit_depths": {
        label: "LPCM sample widths",
        description: "The supported numbers of bits in each PCM sample. Choose from 16, 20 and 24 bits.",
    },
    "audio_format_profile": {
        label: "Audio profile",
        description: "Profile bits for a codec whose descriptor defines them. The available values depend on the audio format.",
    },
    "audio_format_code_ext": {
        label: "Extended audio format",
        description: "Identifies the codec when the primary format code is 15.",
    },
    "red_x": {
        label: "Red x",
        description: "The x coordinate of the display’s red primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "red_y": {
        label: "Red y",
        description: "The y coordinate of the display’s red primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "green_x": {
        label: "Green x",
        description: "The x coordinate of the display’s green primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "green_y": {
        label: "Green y",
        description: "The y coordinate of the display’s green primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "blue_x": {
        label: "Blue x",
        description: "The x coordinate of the display’s blue primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "blue_y": {
        label: "Blue y",
        description: "The y coordinate of the display’s blue primary on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "white_x": {
        label: "White x",
        description: "The x coordinate of the display’s white point on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "white_y": {
        label: "White y",
        description: "The y coordinate of the display’s white point on the CIE 1931 chromaticity diagram. EDID stores coordinates as 10-bit fractions. Use a measured value.",
    },
    "pixel_clock_khz": {
        label: "Pixel clock",
        description: "Total pixels per second, including blanking, in kHz. Base and CTA detailed timings use 10 kHz steps up to 655350 kHz. DisplayID Type I also uses 10 kHz steps. Type VII uses 1 kHz steps.",
    },
    "h_blanking": {
        label: "Horizontal blanking",
        description: "Non-image pixels in each line, including both porches and the sync pulse.",
    },
    "h_front_porch": {
        label: "Horizontal front porch",
        description: "Pixels between the end of the visible line and the horizontal sync pulse.",
    },
    "h_sync_width": {
        label: "Horizontal sync width",
        description: "Duration of the horizontal sync pulse in pixels. It must fit within blanking after the front porch.",
    },
    "v_blanking": {
        label: "Vertical blanking",
        description: "Non-image lines between fields or frames, including the porches and vertical sync pulse.",
    },
    "v_front_porch": {
        label: "Vertical front porch",
        description: "Lines between the end of the visible image and the vertical sync pulse.",
    },
    "v_sync_width": {
        label: "Vertical sync width",
        description: "Duration of the vertical sync pulse in lines. It must fit within blanking after the front porch.",
    },
    "h_sync_positive": {
        label: "Horizontal sync polarity",
        description: "A checked box indicates a positive horizontal sync pulse. Use the polarity specified by the timing.",
    },
    "v_sync_positive": {
        label: "Vertical sync polarity",
        description: "A checked box indicates a positive vertical sync pulse. Use the polarity specified by the timing.",
    },
    "h_sync_polarity": {
        label: "Horizontal sync polarity",
        description: "Choose whether the horizontal sync pulse is positive (+) or negative (−), matching the timing formula or display specification.",
    },
    "v_sync_polarity": {
        label: "Vertical sync polarity",
        description: "Choose whether the vertical sync pulse is positive (+) or negative (−), matching the timing formula or display specification.",
    },
    "interlaced": {
        label: "Interlaced scan",
        description: "Each field carries alternating lines of the image. Two fields make up one frame. Use a timing with compatible field geometry.",
    },
    "h_image_size_mm": {
        label: "Image width",
        description: "Physical width of the displayed image in millimeters. Zero leaves it unspecified.",
    },
    "v_image_size_mm": {
        label: "Image height",
        description: "Physical height of the displayed image in millimeters. Zero leaves it unspecified.",
    },
    "h_border": {
        label: "Horizontal border",
        description: "Border width in pixels on each side of the image.",
    },
    "v_border": {
        label: "Vertical border",
        description: "Border height in lines above and below the image.",
    },
    "flags": {
        label: "Timing flags",
        description: "Bit field describing scan and synchronization properties. Prefer the named controls when available.",
    },
    "refresh_cap": {
        label: "Refresh cap",
        description: "Enter a whole number of hertz. This cap applies across timing lists and adaptive ranges. At least one usable timing must remain.",
    },
    "refresh_hz": {
        label: "Target refresh rate",
        description: "Desired refresh rate in hertz. Timing calculations and pixel clock rounding can change the resulting rate. Check the decoded result before export.",
    },
    "method": {
        label: "Timing calculation",
        description: "CVT, its reduced blanking variants and GTF use different blanking periods. Select a formula supported by the display.",
    },
    "target": {
        label: "Timing location",
        description: "Store a detailed timing in a free base descriptor or a CTA extension with sufficient space.",
    },
    "index": {
        label: "Record position",
        description: "The position of this entry within its record or list.",
    },
    "manufacturer": {
        label: "DisplayID manufacturer",
        description: "Use a three-letter uppercase manufacturer code for DisplayID 1.x. DisplayID 2.x uses a three-byte manufacturer OUI such as AA-BB-CC.",
    },
    "product_code": {
        label: "DisplayID product code",
        description: "A manufacturer-assigned product identifier from 0 to 65535.",
    },
    "serial_number": {
        label: "Serial number",
        description: "A 32-bit unit identifier stored in this record. The base and DisplayID records can contain separate serial numbers.",
    },
    "model_year": {
        label: "DisplayID year",
        description: "Use 2000–2255 for DisplayID 1.x or 2015–2255 for DisplayID 2.x. Leave blank to clear the year (unspecified).",
    },
    "model_string": {
        label: "DisplayID product name",
        description: "Use printable ASCII for DisplayID 2.x and structure 1.2 (DisplayID 1.3 standard). An existing UTF-8 name in structure 1.2 can stay unchanged.",
    },
    "h_blank": {
        label: "Horizontal blanking",
        description: "Pixels for the horizontal front porch, sync pulse and back porch in a DisplayID timing.",
    },
    "v_blank": {
        label: "Vertical blanking",
        description: "Lines for the vertical front porch, sync pulse and back porch in a DisplayID timing.",
    },
    "physical_address": {
        label: "HDMI physical address",
        description: "Four dot-separated port numbers describing the HDMI routing path, using decimal-formatted nibble notation 0–15 (hex A–F accepted, displayed as 10–15).",
    },
    "video_mode_search": {
        label: "Filter video formats",
        description: "Type part of a resolution, refresh rate or code to narrow the available formats.",
    },
    "base.monitor_name": {
        label: "Base block monitor name",
        description: "A printable ASCII name of up to 13 characters stored in the base block (descriptor tag 0xFC). A CTA-861 product information name takes precedence when present.",
    },
    "base.manufacturer_id": {
        label: "Base block manufacturer ID",
        description: "Three uppercase PNP letters identifying the manufacturer in the EDID base block. Some drivers and color profiles pair this code with the model code.",
    },
    "base.model_code": {
        label: "Base block model code",
        description: "A 16-bit product code (0 to 65535) in the EDID base block identifying the model within the manufacturer’s product line.",
    },
    "base.serial_number": {
        label: "Base block serial number",
        description: "A 32-bit numeric serial number stored in the EDID base block. Zero means unspecified. DisplayID records can hold a separate serial number.",
    },
    "base.features.model_year": {
        label: "Base block model year",
        description: "Manufacture or model year in the EDID base block (1990–2245). When the week byte flags a model year, this value represents the model year rather than the manufacture year.",
    },
    "cta.product_information.name": {
        label: "CTA product name",
        description: "Product name stored in the CTA-861 Product Information Block (up to 25 7-bit ASCII bytes). Takes precedence over the base block monitor name when present.",
    },
    "displayid.product_identity.model_year": {
        label: "DisplayID model year",
        description: "Model year in the DisplayID Product Identity block. Use 2000–2255 for DisplayID 1.x or 2015–2255 for DisplayID 2.x. Leave blank to clear the year (unspecified).",
    },
    "displayid.product_identity.manufacturer": {
        label: "DisplayID manufacturer",
        description: "Manufacturer identifier in the DisplayID Product Identity block. Use a three-letter uppercase PNP code for DisplayID 1.x or a three-byte OUI such as AA-BB-CC for DisplayID 2.x.",
    },
    "displayid.product_identity.serial_number": {
        label: "DisplayID serial number",
        description: "A 32-bit unit serial number stored in the DisplayID Product Identity block. Separate from the EDID base block serial number.",
    },
    "displayid.product_identity.product_code": {
        label: "DisplayID product code",
        description: "A 16-bit manufacturer-assigned product code (0 to 65535) in the DisplayID Product Identity block.",
    },
    "displayid.product_identity.model_string": {
        label: "DisplayID product name",
        description: "Product name string in the DisplayID Product Identity block. Use printable ASCII for DisplayID 2.x and structure 1.2; an existing UTF-8 name in structure 1.2 can stay unchanged.",
    },
};

// Templates and decoded fields may have different names for the same value.
const _W3FIX_TOOLTIP_ALIASES = {
    "deep_color_30": "dc_30bit",
    "deep_color_36": "dc_36bit",
    "deep_color_48": "dc_48bit",
    "deep_color_y444": "dc_y444",
    "tmds_clock_mhz": "clock_mhz",
    "content_type_graphics": "graphics",
    "content_type_photo": "photo",
    "content_type_cinema": "cinema",
    "content_type_game": "game",
    "latency_video": "video_ms",
    "latency_audio": "audio_ms",
    "interlaced_latency_video": "interlaced_video_ms",
    "interlaced_latency_audio": "interlaced_audio_ms",
    "did_pixel_clock_khz": "pixel_clock_khz",
    "did_h_active": "h_active",
    "did_h_blank": "h_blank",
    "did_v_active": "v_active",
    "did_v_blank": "v_blank",
    "hdr_max_luminance": "hdr_max_lum",
    "hdr_max_frame_avg_luminance": "hdr_max_avg_lum",
    "hdr_min_luminance": "hdr_min_lum",
    "hdr_max_luminance_cd_m2": "hdr_max_lum",
    "hdr_max_frame_avg_luminance_cd_m2": "hdr_max_avg_lum",
    "hdr_min_luminance_cd_m2": "hdr_min_lum",
    "audio_lpcm_bit_depth": "bit_depths",
    "audio_max_bitrate_kbps": "max_bitrate_kbps",
    "vrr_min_hz": "vrr_min",
    "vrr_max_hz": "vrr_max",
    "audio_format_code": "format_code",
    "audio_format_channels": "channels",
    "audio_format_sample_rates": "sample_rates_khz",
    "colorimetry_bt2020rgb": "bt2020_rgb",
    "colorimetry_bt2020ycc": "bt2020_ycc",
    "colorimetry_dci_p3": "dci_p3",
    "did_manufacturer_id": "manufacturer",
    "did_product_code": "product_code",
    "did_serial_number": "serial_number",
    "did_model_year": "model_year",
    "did_model_string": "model_string",
    "dtd_target": "target",
    "hdr_eotf_sdr": "eotf_sdr",
    "hdr_eotf_hdr": "eotf_hdr",
    "hdr_eotf_smpte2084": "eotf_pq",
    "hdr_eotf_hlg": "eotf_hlg",
    "speaker_alloc_fl_fr": "fl_fr",
    "speaker_alloc_lfe": "lfe",
    "speaker_alloc_fc": "fc",
    "speaker_alloc_rl_rr": "bl_br",
    "speaker_alloc_rc": "bc",
    "speaker_alloc_fl_fr_high": "flc_frc",
    "speaker_alloc_tpsil": "rlc_rrc",
    "video_capability_qs": "qs",
    "video_capability_qy": "qy",
    "video_mode_vic": "vic",
    "video_mode_native": "native",
    "frl_rate": "new_frl_rate",
    "rate_mhz": "max_tmds_char_rate",
    "slices": "dsc_max_slices",
    "chunk_kb": "dsc_max_chunk",
    "rate": "dsc_frl_rate",
    "video_cap_ce_overscan": "ce_overunderscan",
    "video_cap_it_overscan": "it_overunderscan",
    "video_cap_pt_overscan": "pt_overunderscan",
    "width": "h_active",
    "height": "v_active",
    "max_frl_rate": "new_frl_rate",
    "max_tmds_char_rate_mhz": "max_tmds_char_rate",
    "dsc_max_chunk_kib": "dsc_max_chunk",
    "dsc_max_slices_code": "dsc_max_slices",
    "metadata_type1": "hdr_metadata_type1",
    "static_metadata_type1": "hdr_metadata_type1",
    "max_luminance_cd_m2": "hdr_max_lum",
    "max_frame_avg_luminance_cd_m2": "hdr_max_avg_lum",
    "min_luminance_cd_m2": "hdr_min_lum",
    "max_tmds_clock_mhz": "clock_mhz",
    "fapa_start_location": "fapa",
    "scdc_present": "scdc",
    "format_code_extension": "audio_format_code_ext"
};
for (const [alias, key] of Object.entries(_W3FIX_TOOLTIP_ALIASES)) {
    window.TOOLTIPS[alias] = window.TOOLTIPS[key];
}
Object.freeze(window.TOOLTIPS);
