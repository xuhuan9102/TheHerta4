import numpy
from typing import Tuple, Optional


class TBNCodec:
    """
    10-10-10-2 TBN (Tangent-Bitangent-Normal) 编解码器
    用于 EFMI 格式的八面体法线压缩
    
    数据格式 (R10G10B10A2_UINT):
    - X (10-bit): 八面体编码的法线 X 分量
    - Y (10-bit): 八面体编码的法线 Y 分量  
    - Z (10-bit): 编码的切线角度
    - W (2-bit): 标志位 - bit30 为打包标志, bit31 为副切线符号
    """

    @staticmethod
    def oct_decode_vector(data: numpy.ndarray) -> numpy.ndarray:
        """
        八面体解码: 将 2D 编码向量 (x,y) 解码为 3D 法线 (x,y,z)
        
        Args:
            data: shape (N, 2) 的 float32 数组, 范围约 [-1, 1]
            
        Returns:
            shape (N, 3) 的 float32 单位法线向量
        """
        assert data.ndim == 2 and data.shape[1] == 2, 'Array must be 2D with shape (N, 2)'
        # Do not mutate the caller's encoded fields while unfolding.
        x, y = data.copy().T

        z = 1.0 - numpy.abs(x) - numpy.abs(y)
        mask = z < 0.0

        old_xf = x.copy()
        x[mask] = (1.0 - numpy.abs(y[mask])) * numpy.where(old_xf[mask] >= 0, 1.0, -1.0)
        y[mask] = (1.0 - numpy.abs(old_xf[mask])) * numpy.where(y[mask] >= 0, 1.0, -1.0)

        data = numpy.stack([x, y, z], axis=1)
        data /= numpy.linalg.norm(data, axis=1, keepdims=True).clip(1e-8)

        return data

    @staticmethod
    def oct_encode_vector(normals: numpy.ndarray) -> numpy.ndarray:
        """八面体编码：将 3D 法线编码为 2D 向量"""
        # Keep behavior aligned with EFMI-Tools reference implementation.
        norm = numpy.linalg.norm(normals, axis=1, keepdims=True)
        norm = numpy.where(norm < 1e-8, 1.0, norm)
        n = normals / norm

        l1 = numpy.sum(numpy.abs(n), axis=1, keepdims=True)
        inv_l1 = numpy.zeros_like(l1)
        numpy.divide(1.0, l1, out=inv_l1, where=l1 >= 1e-8)
        n *= inv_l1

        mask = n[:, 2] < 0
        n_fold = n.copy()
        n_fold[mask, 0] = (1.0 - numpy.abs(n[mask, 1])) * numpy.where(n[mask, 0] >= 0, 1.0, -1.0)
        n_fold[mask, 1] = (1.0 - numpy.abs(n[mask, 0])) * numpy.where(n[mask, 1] >= 0, 1.0, -1.0)

        return n_fold[:, :2]

    @staticmethod
    def decode_10_10_10_2(data: numpy.ndarray) -> numpy.ndarray:
        """
        解包 10-10-10-2 编码的 uint32 数据
        
        Args:
            data: shape (N,) 的 uint32 数组
            
        Returns:
            shape (N, 5) 的 float32 数组: [x, y, z, packed_flag, sign_flag]
        """
        assert data.ndim == 1, 'Array for 10-10-10-2 decoding must be 1D'
        assert data.dtype == numpy.uint32, 'Array for 10-10-10-2 decoding must have dtype uint32'

        x = data & 0x3FF
        y = (data >> 10) & 0x3FF
        z = (data >> 20) & 0x3FF

        def sign_extend_10bit(v):
            v = v.astype(numpy.int32)
            return numpy.where(v >= 512, v - 1024, v)

        x_s, y_s, z_s = sign_extend_10bit(x), sign_extend_10bit(y), sign_extend_10bit(z)

        scale = 1.0 / 511.0

        bit_30 = numpy.where((data >> 30) & 1, 1, 0)
        bit_31 = numpy.where((data >> 31) & 1, 1, 0)

        decoded = numpy.stack([x_s * scale, y_s * scale, z_s * scale, bit_30, bit_31], axis=1)

        return decoded

    @staticmethod
    def encode_10_10_10_2(data: numpy.ndarray) -> numpy.ndarray:
        """打包 3 个浮点数和 2 个布尔值为 10-10-10-2 编码的 uint32"""

        assert data.ndim == 2, 'Array for 10-10-10-2 encoding must be 2D'
        assert data.shape[1] == 5, 'Array for 10-10-10-2 encoding must be with shape (N, 5)'
        assert numpy.issubdtype(data.dtype, numpy.floating), 'Array must have floating dtype'

        flags = data[:, 3:].astype(numpy.int32)
        data_vals = data[:, 0:3]

        data_vals = numpy.nan_to_num(data_vals * 511, nan=0.0, posinf=511.0, neginf=-511.0)
        data_vals = numpy.rint(data_vals).astype(numpy.int32)
        data_vals = numpy.clip(data_vals, -511, 511)
        data_vals &= 0x3FF

        packed = (data_vals[:, 0] | 
                  (data_vals[:, 1] << 10) | 
                  (data_vals[:, 2] << 20) | 
                  (flags[:, 0] << 30) | 
                  (flags[:, 1] << 31))

        return packed.astype(numpy.uint32)

    @staticmethod
    def encode_tangents(tangents: numpy.ndarray, normals: numpy.ndarray) -> numpy.ndarray:
        """
        将切线编码为角度值
        
        Args:
            tangents: shape (N, 3) 的切线向量
            normals: shape (N, 3) 的法线向量
            
        Returns:
            shape (N,) 的 float32 角度编码值, 范围约 [-1, 1]
        """
        normals = numpy.nan_to_num(normals, nan=0.0, posinf=1.0, neginf=-1.0)
        tangents = numpy.nan_to_num(tangents, nan=0.0, posinf=1.0, neginf=-1.0)
        
        n_norms = numpy.linalg.norm(normals, axis=1, keepdims=True)
        n_norms = numpy.where(n_norms < 1e-8, 1.0, n_norms)
        normals = normals / n_norms
        
        t_norms = numpy.linalg.norm(tangents, axis=1, keepdims=True)
        t_norms = numpy.where(t_norms < 1e-8, 1.0, t_norms)
        tangents = tangents / t_norms

        R = numpy.stack([
            normals[:, 1] - normals[:, 2],
            normals[:, 2] - normals[:, 0],
            normals[:, 0] - normals[:, 1]
        ], axis=1)

        R_norm = numpy.linalg.norm(R, axis=1, keepdims=True)
        R_norm = numpy.where(R_norm < 1e-8, 1.0, R_norm)
        small_mask = (R_norm[:, 0] < 1e-6) | numpy.isnan(R_norm[:, 0])

        if numpy.any(small_mask):
            helper = numpy.where(
                numpy.abs(normals[:, 0:1]) < 0.9, 
                numpy.array([1.0, 0.0, 0.0]), 
                numpy.array([0.0, 1.0, 0.0])
            )
            v_perp = numpy.cross(normals, helper)
            v_perp_norm = numpy.linalg.norm(v_perp, axis=1, keepdims=True)
            v_perp_norm = numpy.where(v_perp_norm < 1e-8, 1.0, v_perp_norm)
            v_perp = v_perp / v_perp_norm
            R = numpy.where(small_mask[:, None], v_perp, R / R_norm)
        else:
            R = R / R_norm

        B = numpy.cross(R, normals)
        B_norm = numpy.linalg.norm(B, axis=1, keepdims=True)
        B_norm = numpy.where(B_norm < 1e-8, 1.0, B_norm)
        B = B / B_norm

        cos_theta = numpy.sum(tangents * R, axis=1)
        sin_theta = numpy.sum(tangents * B, axis=1)

        cos_theta = numpy.clip(cos_theta, -1.0, 1.0)
        sin_theta = numpy.clip(sin_theta, -1.0, 1.0)

        denom = numpy.abs(cos_theta) + numpy.abs(sin_theta)
        safe_denom = numpy.where(denom > 1e-8, denom, 1.0)
        u_t = numpy.where(denom > 1e-8, cos_theta / safe_denom, 0.0)
        # Endfield VS reconstructs cos on the diamond as 1 - 2*abs(t).
        t = (1 - u_t) / 2.0

        s = numpy.where(sin_theta == 0.0, 1.0, numpy.sign(sin_theta))
        t = numpy.copysign(t, s)

        return t.astype(numpy.float32)

    @staticmethod
    def decode_tbn_data(
        data: numpy.ndarray, 
        debug: bool = False
    ) -> numpy.ndarray:
        """
        解码 10-10-10-2 TBN 数据为法线
        
        Args:
            data: shape (N,) 的 uint32 编码数据
            debug: 是否返回调试信息 (法线, 编码切线, 副切线符号)
            
        Returns:
            默认返回 shape (N, 3) 的法线
            debug=True 时返回 (normals, encoded_tangents, bitangent_signs)
        """
        assert data.ndim == 1, 'Array for 10-10-10-2 decoding must be 1D'
        assert data.dtype == numpy.uint32, 'Array must have dtype uint32'

        decoded = TBNCodec.decode_10_10_10_2(data)

        packed_flags = decoded[:, 3]
        if not numpy.all(packed_flags == 1):
            print("[TBNCodec] WARNING: Not all packed flags are set to 1, data may not be 10-10-10-2 encoded")

        normals = TBNCodec.oct_decode_vector(decoded[:, :2])

        if debug:
            encoded_tangents = decoded[:, 2]
            bitangent_signs = numpy.where(decoded[:, 4] == 1, 1, -1)
            return normals, encoded_tangents, bitangent_signs
        else:
            return normals

    @staticmethod
    def encode_tbn_data(
        normals: numpy.ndarray, 
        tangents: numpy.ndarray, 
        bitangent_signs: numpy.ndarray
    ) -> numpy.ndarray:
        """
        编码法线、切线和副切线符号为 10-10-10-2 格式
        
        Args:
            normals: shape (N, 3) 的法线向量
            tangents: shape (N, 3) 的切线向量
            bitangent_signs: shape (N,) 的副切线符号 (-1 或 1)
            
        Returns:
            shape (N,) 的 uint32 编码数据
        """
        assert normals.ndim == 2 and normals.shape[1] == 3, 'Normals must be shape (N, 3)'
        assert tangents.ndim == 2 and tangents.shape[1] == 3, 'Tangents must be shape (N, 3)'
        assert bitangent_signs.ndim == 1, 'Bitangent signs must be 1D'
        assert numpy.issubdtype(normals.dtype, numpy.floating), 'Normals must have floating dtype'
        assert numpy.issubdtype(tangents.dtype, numpy.floating), 'Tangents must have floating dtype'
        assert numpy.issubdtype(bitangent_signs.dtype, numpy.floating), 'Bitangent signs must have floating dtype'

        if len(normals) != len(tangents) or len(normals) != len(bitangent_signs):
            raise ValueError('TBN arrays must have matching lengths')
        for label, vectors in (('normal', normals), ('tangent', tangents)):
            invalid = ~numpy.isfinite(vectors).all(axis=1) | (numpy.linalg.norm(vectors, axis=1) < 1e-8)
            if invalid.any():
                raise ValueError(f'Invalid EFMI {label} at corners {numpy.flatnonzero(invalid)[:8].tolist()}')
        if not numpy.isfinite(bitangent_signs).all() or not numpy.isin(bitangent_signs, (-1.0, 1.0)).all():
            raise ValueError('EFMI bitangent signs must be -1 or +1')

        encoded_normals = TBNCodec.oct_encode_vector(normals)
        # The GPU builds its tangent basis from the quantized normal. Computing
        # the angle against the unquantized basis amplifies error near diagonals.
        quantized_xy = numpy.rint(encoded_normals * 511.0) / 511.0
        decoded_normals = TBNCodec.oct_decode_vector(quantized_xy)
        projected = tangents - numpy.sum(tangents * decoded_normals, axis=1, keepdims=True) * decoded_normals
        if (numpy.linalg.norm(projected, axis=1) < 1e-8).any():
            raise ValueError('EFMI tangent is parallel to its normal')
        encoded_tangents = TBNCodec.encode_tangents(projected, decoded_normals)

        packed_flags = numpy.ones(len(bitangent_signs))
        sign_flags = (bitangent_signs + 1) * 0.5

        data = numpy.stack([
            encoded_normals[:, 0], 
            encoded_normals[:, 1], 
            encoded_tangents, 
            packed_flags, 
            sign_flags
        ], axis=1)
        
        encoded = TBNCodec.encode_10_10_10_2(data)

        return encoded


    @staticmethod
    def encode_efmi_tools_r32_uint_from_tbn(
        normals: numpy.ndarray,
        tangents: numpy.ndarray,
        bitangent_signs: numpy.ndarray,
        flip_texcoord_v: bool = True,
        flip_bitangent_sign: bool = True,
    ) -> numpy.ndarray:
        """将 TBN 打包为 R10G10B10A2_UINT 格式（兼容 EFMI-Tools）"""
        n = numpy.asarray(normals, dtype=numpy.float32)
        t = numpy.array(tangents, dtype=numpy.float32, copy=True)
        b = numpy.array(bitangent_signs, dtype=numpy.float32, copy=True).reshape(-1)

        if n.ndim != 2 or n.shape[1] != 3:
            raise ValueError('normals must be shape (N, 3)')
        if t.ndim != 2 or t.shape[1] != 3:
            raise ValueError('tangents must be shape (N, 3)')
        if b.ndim != 1 or b.shape[0] != n.shape[0]:
            raise ValueError('bitangent_signs must be shape (N,) and match normals count')

        if flip_texcoord_v:
            t *= -1.0
        if flip_bitangent_sign:
            b *= -1.0

        return TBNCodec.encode_tbn_data(n, t, b)
    
    @staticmethod
    def decode_octahedral_r32_uint(data: numpy.ndarray) -> numpy.ndarray:
        """解码八面体 R32_UINT 格式为法线向量"""

        raw = data.astype(numpy.uint32)
        
        mask_10bit = 0x3FF
        x_raw = raw & mask_10bit
        y_raw = (raw >> 10) & mask_10bit
        
        x_int = x_raw.astype(numpy.int32)
        y_int = y_raw.astype(numpy.int32)
        
        x_int = numpy.where(x_int >= 512, x_int - 1024, x_int)
        y_int = numpy.where(y_int >= 512, y_int - 1024, y_int)

        scale = 1.0 / 511.0
        x = x_int * scale
        y = y_int * scale

        z = 1.0 - numpy.abs(x) - numpy.abs(y)
        
        t = z < 0
        sign_x = numpy.where(x_int >= 0, 1.0, -1.0)
        sign_y = numpy.where(y_int >= 0, 1.0, -1.0)
        
        wrapped_x = (1.0 - numpy.abs(y)) * sign_x
        wrapped_y = (1.0 - numpy.abs(x)) * sign_y
        
        nx = numpy.where(t, wrapped_x, x)
        ny = numpy.where(t, wrapped_y, y)
        nz = z

        norm = numpy.sqrt(nx * nx + ny * ny + nz * nz)
        norm = numpy.where(norm == 0, 1.0, norm)

        nx /= norm
        ny /= norm
        nz /= norm

        return numpy.column_stack((nx, ny, nz)).astype(numpy.float32)
